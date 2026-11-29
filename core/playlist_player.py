"""Playlist execution engine — plays macros in sequence."""
from dataclasses import dataclass
import json
import logging
import os
import threading
import time
from typing import List, Tuple

from core.action import Action, collect_action_validation_issues, deserialize_actions_payload
from core.player import Player
from core.playlist import Playlist

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PlaylistEntryEvent:
    """Runtime event emitted for playlist entry warnings and failures."""

    entry_index: int
    entry_name: str
    code: str
    severity: str
    message: str
    macro_path: str
    resolved_path: str = ''


@dataclass(frozen=True)
class PlaylistRunSummary:
    """Summary of the most recent playlist run."""

    reason: str
    executed_entries: int
    skipped_entries: int
    failed_entries: int
    warnings: int
    issues: Tuple[PlaylistEntryEvent, ...] = ()


class PlaylistEntryLoadError(RuntimeError):
    """Raised when a playlist entry cannot be loaded for runtime playback."""

    def __init__(self, event: PlaylistEntryEvent):
        super().__init__(event.message)
        self.event = event


class PlaylistPlayer:
    """Plays a sequence of macros from a Playlist."""

    def __init__(self):
        self.running = False
        self.paused = False
        self.current_entry_index = -1
        self.current_player = None
        self.last_run_summary = None
        self._thread = None
        self._pause_event = threading.Event()
        self._pause_event.set()

        # Callbacks
        self.on_entry_start = None    # callback(entry_index, entry)
        self.on_entry_finished = None # callback(entry_index, entry)
        self.on_entry_status = None   # callback(event)
        self.on_playlist_finished = None  # callback()
        self.on_progress = None       # callback(entry_index, total_entries, loop_num)

    def has_active_worker(self):
        """Return True while the playlist worker thread is still alive."""
        return self._thread is not None and self._thread.is_alive()

    def wait(self, timeout=None):
        """Wait for the playlist worker to finish."""
        thread = self._thread
        if thread is None:
            return True

        if thread is threading.current_thread():
            logger.debug("Ignoring wait() call from playlist worker thread")
            return False

        thread.join(timeout)
        return not thread.is_alive()

    @staticmethod
    def _entry_display_name(entry_index, entry, resolved_path=''):
        return (
            getattr(entry, 'name', '')
            or os.path.basename(resolved_path or getattr(entry, 'macro_path', ''))
            or f"Entry {entry_index + 1}"
        )

    def _build_entry_event(self, entry_index, entry, code, severity, message, resolved_path=''):
        return PlaylistEntryEvent(
            entry_index=entry_index,
            entry_name=self._entry_display_name(entry_index, entry, resolved_path),
            code=code,
            severity=severity,
            message=message,
            macro_path=getattr(entry, 'macro_path', ''),
            resolved_path=resolved_path,
        )

    @staticmethod
    def _summarize_errors(errors, limit=2):
        if not errors:
            return ''

        preview = '; '.join(errors[:limit])
        if len(errors) > limit:
            preview += f"; ... and {len(errors) - limit} more"
        return preview

    def _emit_entry_event(self, event, issues=None, store_issue=False):
        if event.severity == 'error':
            logger.error(event.message)
        elif event.severity == 'warning':
            logger.warning(event.message)
        else:
            logger.info(event.message)

        if store_issue and issues is not None:
            issues.append(event)

        if self.on_entry_status:
            try:
                self.on_entry_status(event)
            except Exception:
                pass

    def play(self, playlist, background_mode=False, override_hwnd=None, target_title='', target_class='', game_mode=False, allow_focus_fallback=False):
        """Start playing a playlist."""
        if self.running or self.has_active_worker():
            return False

        if background_mode:
            logger.info("Playlist background mode is currently parked; running entries in foreground mode")
            background_mode = False
            allow_focus_fallback = False

        snapshot_path = getattr(playlist, 'filepath', None)
        playlist_snapshot = Playlist.from_dict(
            playlist.to_dict(filepath=snapshot_path),
            filepath=snapshot_path,
        )

        self.running = True
        self.paused = False
        self.last_run_summary = None
        self._pause_event.set()

        self._thread = threading.Thread(
            target=self._play_thread,
            args=(playlist_snapshot, background_mode, override_hwnd, target_title, target_class, game_mode, allow_focus_fallback),
            daemon=True
        )
        self._thread.start()
        return True

    def stop(self):
        """Stop playlist execution."""
        self.running = False
        self.paused = False
        self._pause_event.set()
        if self.current_player:
            try:
                self.current_player.stop()
            except Exception as e:
                logger.warning(f"Error stopping playlist entry player: {e}")

    def pause(self):
        """Pause current macro and playlist."""
        if not self.running or self.paused:
            return False

        self.paused = True
        self._pause_event.clear()
        if self.current_player:
            self.current_player.pause()
        return True

    def resume(self):
        """Resume playlist execution."""
        if not self.running or not self.paused:
            return False

        self.paused = False
        self._pause_event.set()
        if self.current_player:
            self.current_player.resume()
        return True

    def toggle_pause(self):
        if self.paused:
            return self.resume()
        return self.pause()

    def _play_thread(self, playlist, background_mode, override_hwnd, target_title, target_class, game_mode, allow_focus_fallback):
        """Main playlist execution thread."""
        total_loops = playlist.loop_playlist if playlist.loop_playlist > 0 else float('inf')
        loop_num = 0
        shared_variables = {}
        executed_entries = 0
        skipped_entries = 0
        failed_entries = 0
        issues = []
        finish_reason = 'completed'

        try:
            while loop_num < total_loops and self.running:
                loop_num += 1
                loop_executed_entries = 0

                for i, entry in enumerate(playlist.entries):
                    if not self.running:
                        finish_reason = 'stopped'
                        break

                    if not self._pause_event.is_set():
                        self._pause_event.wait()
                    if not self.running:
                        finish_reason = 'stopped'
                        break

                    self.current_entry_index = i
                    validation = playlist.validate_entry(entry)
                    entry_name = self._entry_display_name(i, entry, validation.resolved_path)

                    if validation.code == 'disabled':
                        skipped_entries += 1
                        self._emit_entry_event(self._build_entry_event(
                            i,
                            entry,
                            'disabled',
                            'info',
                            f"Entry {i + 1} '{entry_name}' is disabled and was skipped.",
                            validation.resolved_path,
                        ))
                        continue

                    if validation.code == 'zero_loops':
                        skipped_entries += 1
                        self._emit_entry_event(
                            self._build_entry_event(
                                i,
                                entry,
                                'zero_loops',
                                'warning',
                                f"Entry {i + 1} '{entry_name}' was skipped because its loop count is 0.",
                                validation.resolved_path,
                            ),
                            issues,
                            store_issue=True,
                        )
                        continue

                    if validation.code != 'ok':
                        failed_entries += 1
                        self._emit_entry_event(
                            self._build_entry_event(
                                i,
                                entry,
                                validation.code,
                                'error',
                                f"Entry {i + 1} '{entry_name}' could not run: {validation.detail}",
                                validation.resolved_path,
                            ),
                            issues,
                            store_issue=True,
                        )
                        continue

                    try:
                        actions, warning_events = self._load_macro_actions(
                            entry_index=i,
                            entry=entry,
                            resolved_path=validation.resolved_path,
                        )
                    except PlaylistEntryLoadError as e:
                        failed_entries += 1
                        self._emit_entry_event(e.event, issues, store_issue=True)
                        continue

                    if self.on_entry_start:
                        try:
                            self.on_entry_start(i, entry)
                        except Exception:
                            pass

                    if self.on_progress:
                        try:
                            self.on_progress(i, len(playlist.entries), loop_num)
                        except Exception:
                            pass

                    for warning_event in warning_events:
                        self._emit_entry_event(warning_event, issues, store_issue=True)

                    player = Player()
                    entry_override_hwnd = override_hwnd

                    if playlist.share_variables and shared_variables:
                        player._variables = shared_variables.copy()
                        logger.debug(
                            f"Seeded playlist entry '{entry_name}' with {len(shared_variables)} shared variable(s)"
                        )

                    if background_mode and entry_override_hwnd is None and (target_title or target_class):
                        try:
                            resolved_hwnd = player.find_target_window(target_title, target_class)
                        except Exception as e:
                            logger.warning(f"Failed to resolve playlist background target: {e}")
                            resolved_hwnd = 0

                        if resolved_hwnd:
                            entry_override_hwnd = resolved_hwnd
                            logger.debug(
                                f"Resolved playlist background target for '{entry_name}' to hwnd={resolved_hwnd}"
                            )

                    self.current_player = player

                    try:
                        player.play(
                            actions=actions,
                            loops=entry.loops,
                            speed=entry.speed,
                            background_mode=background_mode,
                            override_hwnd=entry_override_hwnd,
                            game_mode=game_mode,
                            allow_focus_fallback=allow_focus_fallback,
                        )
                    except Exception as e:
                        failed_entries += 1
                        self.current_player = None
                        self._emit_entry_event(
                            self._build_entry_event(
                                i,
                                entry,
                                'playback_start_failed',
                                'error',
                                f"Entry {i + 1} '{entry_name}' failed to start: {e}",
                                validation.resolved_path,
                            ),
                            issues,
                            store_issue=True,
                        )
                        continue

                    while not player.wait(timeout=0.1):
                        if not self.running:
                            player.stop()

                    run_result = player.last_run_result

                    if playlist.share_variables and hasattr(player, '_variables'):
                        shared_variables.update(player._variables)

                    self.current_player = None

                    if not self.running:
                        finish_reason = 'stopped'
                        break

                    if run_result and run_result.reason == 'failed':
                        failed_entries += 1
                        self._emit_entry_event(
                            self._build_entry_event(
                                i,
                                entry,
                                'playback_failed',
                                'error',
                                f"Entry {i + 1} '{entry_name}' failed during playback.",
                                validation.resolved_path,
                            ),
                            issues,
                            store_issue=True,
                        )
                        continue

                    if run_result and run_result.error_count > 0:
                        self._emit_entry_event(
                            self._build_entry_event(
                                i,
                                entry,
                                'playback_errors',
                                'warning',
                                f"Entry {i + 1} '{entry_name}' completed with {run_result.error_count} playback error(s).",
                                validation.resolved_path,
                            ),
                            issues,
                            store_issue=True,
                        )

                    if run_result and run_result.reason == 'stopped':
                        self._emit_entry_event(
                            self._build_entry_event(
                                i,
                                entry,
                                'playback_stopped',
                                'warning',
                                f"Entry {i + 1} '{entry_name}' stopped before completion.",
                                validation.resolved_path,
                            ),
                            issues,
                            store_issue=True,
                        )

                    executed_entries += 1
                    loop_executed_entries += 1

                    if self.on_entry_finished:
                        try:
                            self.on_entry_finished(i, entry)
                        except Exception:
                            pass

                    if entry.delay_after > 0 and self.running and i < len(playlist.entries) - 1:
                        delay_end = time.monotonic() + entry.delay_after
                        while time.monotonic() < delay_end and self.running:
                            if not self._pause_event.is_set():
                                self._pause_event.wait()
                            time.sleep(0.05)

                if not self.running:
                    finish_reason = 'stopped'
                    break

                if loop_executed_entries == 0:
                    self._emit_entry_event(
                        PlaylistEntryEvent(
                            entry_index=-1,
                            entry_name=playlist.name,
                            code='no_entries_executed',
                            severity='warning',
                            message=(
                                f"Playlist '{playlist.name}' stopped after loop {loop_num} because no entries ran successfully."
                            ),
                            macro_path='',
                            resolved_path=getattr(playlist, 'filepath', '') or '',
                        ),
                        issues,
                        store_issue=True,
                    )
                    break

            if not self.running and finish_reason == 'completed':
                finish_reason = 'stopped'

        except Exception as e:
            finish_reason = 'error'
            if self.current_player:
                self.current_player.stop()
            logger.error(f"Playlist execution error: {e}", exc_info=True)
        finally:
            warning_count = sum(1 for issue in issues if issue.severity == 'warning')
            self.last_run_summary = PlaylistRunSummary(
                reason=finish_reason,
                executed_entries=executed_entries,
                skipped_entries=skipped_entries,
                failed_entries=failed_entries,
                warnings=warning_count,
                issues=tuple(issues),
            )
            self._thread = None
            self.running = False
            self.paused = False
            self.current_entry_index = -1
            self.current_player = None
            if self.on_playlist_finished:
                try:
                    self.on_playlist_finished()
                except Exception:
                    pass

    def _load_macro_actions(self, entry_index, entry, resolved_path):
        """Load macro actions from a JSON file with per-entry validation context."""
        entry_name = self._entry_display_name(entry_index, entry, resolved_path)

        try:
            with open(resolved_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except FileNotFoundError as e:
            raise PlaylistEntryLoadError(self._build_entry_event(
                entry_index,
                entry,
                'missing_file',
                'error',
                f"Entry {entry_index + 1} '{entry_name}' could not be loaded because the file does not exist: {resolved_path}",
                resolved_path,
            )) from e
        except json.JSONDecodeError as e:
            raise PlaylistEntryLoadError(self._build_entry_event(
                entry_index,
                entry,
                'invalid_json',
                'error',
                f"Entry {entry_index + 1} '{entry_name}' contains invalid JSON: {e}",
                resolved_path,
            )) from e
        except UnicodeDecodeError as e:
            # A file with invalid UTF-8 must fail only this entry, not the
            # whole playlist run.
            raise PlaylistEntryLoadError(self._build_entry_event(
                entry_index,
                entry,
                'invalid_json',
                'error',
                f"Entry {entry_index + 1} '{entry_name}' is not valid UTF-8: {e}",
                resolved_path,
            )) from e
        except OSError as e:
            raise PlaylistEntryLoadError(self._build_entry_event(
                entry_index,
                entry,
                'unreadable_file',
                'error',
                f"Entry {entry_index + 1} '{entry_name}' could not be opened: {e}",
                resolved_path,
            )) from e

        try:
            actions, errors, total_actions = deserialize_actions_payload(data, source=resolved_path)
        except ValueError as e:
            raise PlaylistEntryLoadError(self._build_entry_event(
                entry_index,
                entry,
                'invalid_macro_format',
                'error',
                f"Entry {entry_index + 1} '{entry_name}' could not be loaded: {e}",
                resolved_path,
            )) from e

        if total_actions == 0:
            raise PlaylistEntryLoadError(self._build_entry_event(
                entry_index,
                entry,
                'empty_macro',
                'error',
                f"Entry {entry_index + 1} '{entry_name}' was skipped because the macro file is empty.",
                resolved_path,
            ))

        if not actions:
            error_preview = self._summarize_errors(errors, limit=2)
            detail = f" {error_preview}" if error_preview else ''
            raise PlaylistEntryLoadError(self._build_entry_event(
                entry_index,
                entry,
                'no_valid_actions',
                'error',
                f"Entry {entry_index + 1} '{entry_name}' was skipped because no valid actions could be loaded.{detail}",
                resolved_path,
            ))

        warning_events = []
        if errors:
            error_preview = self._summarize_errors(errors, limit=2)
            warning_events.append(self._build_entry_event(
                entry_index,
                entry,
                'partial_macro',
                'warning',
                f"Entry {entry_index + 1} '{entry_name}' loaded {len(actions)}/{total_actions} actions. {len(errors)} invalid action(s) were skipped: {error_preview}",
                resolved_path,
            ))

        validation_issues = collect_action_validation_issues(actions)
        if validation_issues:
            issue_preview = self._summarize_errors(validation_issues, limit=2)
            warning_events.append(self._build_entry_event(
                entry_index,
                entry,
                'macro_validation',
                'warning',
                f"Entry {entry_index + 1} '{entry_name}' has {len(validation_issues)} semantic validation issue(s): {issue_preview}",
                resolved_path,
            ))

        return actions, warning_events
