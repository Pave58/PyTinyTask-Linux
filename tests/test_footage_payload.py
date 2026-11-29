import os
import sys
import json
import shutil
import unittest
from unittest import mock


TESTS_DIR = os.path.dirname(__file__)
PROJECT_DIR = os.path.abspath(os.path.join(TESTS_DIR, '..'))
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)


from core.footage import (
    FootageStore,
    build_external_footage_payload,
    build_macro_payload,
    clone_footage_frames,
    copy_footage_source_to_temp,
    create_temp_footage_store,
    delete_footage_store,
    deserialize_footage_payload,
    export_footage_store,
    get_sidecar_path_for_macro,
    is_compressed_footage_store,
    is_temp_footage_path,
    open_footage_store_from_payload,
)
from core import footage
from core.macro_format import MACRO_FORMAT, MACRO_SCHEMA_VERSION


class FootagePayloadTests(unittest.TestCase):
    def test_build_macro_payload_uses_current_envelope_without_footage(self):
        actions = [{'type': 'click', 'timestamp': 0, 'data': {}}]

        payload = build_macro_payload(actions, [])

        self.assertIsInstance(payload, dict)
        self.assertEqual(payload['format'], MACRO_FORMAT)
        self.assertEqual(payload['version'], MACRO_SCHEMA_VERSION)
        self.assertEqual(payload['actions'], actions)
        self.assertNotIn('footage', payload)

    def test_build_macro_payload_can_store_editor_view_state_without_footage(self):
        actions = [{'type': 'click', 'timestamp': 0, 'data': {}}]
        editor_state = {'viewport': {'zoom': 1.5, 'pan_x': 120.0, 'pan_y': -30.0}}

        payload = build_macro_payload(actions, [], editor_state=editor_state)

        self.assertIsInstance(payload, dict)
        self.assertEqual(payload['actions'], actions)
        self.assertEqual(payload['editor'], editor_state)
        self.assertNotIn('footage', payload)

    def test_build_macro_payload_does_not_embed_inline_footage_frames(self):
        actions = [{'type': 'click', 'timestamp': 0, 'data': {}}]
        frames = [
            {
                'timestamp': 0.25,
                'image': b'jpeg-bytes',
                'format': 'jpeg',
                'source_rect': [0, 0, 1920, 1080],
                'cursor_position': [320, 240],
            }
        ]

        payload = build_macro_payload(actions, frames)
        restored = deserialize_footage_payload(payload)

        self.assertIsInstance(payload, dict)
        self.assertEqual(payload['actions'], actions)
        self.assertNotIn('footage', payload)
        self.assertEqual(restored, [])

    def test_clone_footage_frames_copies_image_bytes(self):
        frames = [{'timestamp': 0.0, 'image': bytearray(b'abc')}]

        cloned = clone_footage_frames(frames)
        frames[0]['image'][0] = ord('z')

        self.assertEqual(cloned[0]['image'], b'abc')

    def test_frame_lookup_keeps_timestamp_order_without_offset_scans(self):
        store = create_temp_footage_store()
        try:
            # Insert out of order to ensure the primary-key map is not merely
            # relying on insertion order.
            store.append_frame(2.0, b'two')
            store.append_frame(0.0, b'zero')
            store.append_frame(1.0, b'one')

            self.assertEqual(store.list_timestamps(), [0.0, 1.0, 2.0])
            self.assertEqual(store.get_frame(0)['image'], b'zero')
            self.assertEqual(store.get_frame(1)['image'], b'one')
            self.assertEqual(store.get_frame(2)['image'], b'two')
            self.assertEqual(store.get_frame('1')['image'], b'one')
            self.assertIsNone(store.get_frame('not-an-index'))
            self.assertIsNone(store.get_frame(3))

            store.append_frame(3.0, b'three')
            self.assertEqual(store.get_frame(3)['image'], b'three')
        finally:
            path = store.path
            store.close()
            delete_footage_store(path)

    def test_external_footage_payload_uses_sidecar_not_json_base64(self):
        actions = [{'type': 'click', 'timestamp': 0, 'data': {}}]

        temp_dir = os.path.join(PROJECT_DIR, 'tmp_test_footage_payload')
        shutil.rmtree(temp_dir, ignore_errors=True)
        os.makedirs(temp_dir, exist_ok=True)
        try:
            macro_path = os.path.join(temp_dir, 'macro.json')
            sidecar_path = get_sidecar_path_for_macro(macro_path)
            raw_store_path = os.path.join(temp_dir, 'raw.pttf')
            store = FootageStore(raw_store_path, writable=True)
            try:
                store.append_frame(0.5, b'jpeg-bytes', [0, 0, 1920, 1080], [123, 456])
            finally:
                store.close()

            metadata = export_footage_store(raw_store_path, sidecar_path)
            self.assertIsNotNone(metadata)
            self.assertTrue(is_compressed_footage_store(sidecar_path))

            footage_ref = build_external_footage_payload(macro_path, sidecar_path)
            payload = build_macro_payload(actions, footage_ref=footage_ref)

            self.assertIsInstance(payload, dict)
            self.assertEqual(payload['actions'], actions)
            self.assertIn('external', payload['footage'])
            self.assertEqual(payload['footage']['storage'], 'sqlite-lzma')
            self.assertNotIn('image_b64', json.dumps(payload))
            restored_frames = deserialize_footage_payload(payload, macro_path=macro_path)
            self.assertEqual(len(restored_frames), 1)
            self.assertEqual(restored_frames[0]['image'], b'jpeg-bytes')

            opened = open_footage_store_from_payload(payload, macro_path=macro_path)
            try:
                self.assertIsNotNone(opened)
                self.assertTrue(is_temp_footage_path(opened.path))
                frame = opened.get_frame(0)
                self.assertEqual(frame['timestamp'], 0.5)
                self.assertEqual(frame['image'], b'jpeg-bytes')
                self.assertEqual(frame['source_rect'], [0, 0, 1920, 1080])
                self.assertEqual(frame['cursor_position'], [123, 456])
            finally:
                if opened:
                    opened_path = opened.path
                    opened.close()
                    delete_footage_store(opened_path)
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_inline_footage_frames_are_ignored(self):
        actions = [{'type': 'click', 'timestamp': 0, 'data': {}}]
        payload = {
            'format': MACRO_FORMAT,
            'version': MACRO_SCHEMA_VERSION,
            'actions': actions,
            'footage': {
                'version': 1,
                'fps': 12,
                'frames': [{'timestamp': 0.75, 'image_b64': 'aW5saW5lLWpwZWc='}],
            },
        }

        self.assertEqual(deserialize_footage_payload(payload), [])
        self.assertIsNone(open_footage_store_from_payload(payload))

    def test_old_external_store_without_cursor_column_is_rejected(self):
        temp_dir = os.path.join(PROJECT_DIR, 'tmp_test_old_footage_schema')
        shutil.rmtree(temp_dir, ignore_errors=True)
        os.makedirs(temp_dir, exist_ok=True)
        try:
            db_path = os.path.join(temp_dir, 'old.pttf')
            macro_path = os.path.join(temp_dir, 'macro.json')
            import sqlite3

            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    """
                    CREATE TABLE frames (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        timestamp REAL NOT NULL,
                        image BLOB NOT NULL,
                        source_rect TEXT,
                        format TEXT NOT NULL DEFAULT 'jpeg',
                        width INTEGER NOT NULL DEFAULT 854,
                        height INTEGER NOT NULL DEFAULT 480
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO frames(timestamp, image, source_rect, format, width, height)
                    VALUES(?, ?, ?, ?, ?, ?)
                    """,
                    (0.1, b'old-jpeg', '[0,0,1920,1080]', 'jpeg', 854, 480),
                )
                conn.commit()
            finally:
                conn.close()

            payload = {
                'format': MACRO_FORMAT,
                'version': MACRO_SCHEMA_VERSION,
                'actions': [],
                'footage': {
                    'version': 2,
                    'external': os.path.basename(db_path),
                    'storage': 'sqlite',
                },
            }

            self.assertIsNone(open_footage_store_from_payload(payload, macro_path=macro_path))
            self.assertEqual(deserialize_footage_payload(payload, macro_path=macro_path), [])
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_uncompressed_external_store_is_rejected(self):
        temp_dir = os.path.join(PROJECT_DIR, 'tmp_test_uncompressed_footage')
        shutil.rmtree(temp_dir, ignore_errors=True)
        os.makedirs(temp_dir, exist_ok=True)
        try:
            macro_path = os.path.join(temp_dir, 'macro.json')
            sidecar_path = get_sidecar_path_for_macro(macro_path)
            store = FootageStore(sidecar_path, writable=True)
            try:
                store.append_frame(0.1, b'plain-jpeg', [0, 0, 100, 100], [5, 6])
            finally:
                store.close()

            self.assertFalse(is_compressed_footage_store(sidecar_path))
            self.assertIsNone(build_external_footage_payload(macro_path, sidecar_path))

            payload = {
                'format': MACRO_FORMAT,
                'version': MACRO_SCHEMA_VERSION,
                'actions': [],
                'footage': {
                    'version': 3,
                    'external': os.path.basename(sidecar_path),
                    'storage': 'sqlite-lzma',
                },
            }

            self.assertIsNone(open_footage_store_from_payload(payload, macro_path=macro_path))
            self.assertEqual(deserialize_footage_payload(payload, macro_path=macro_path), [])
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_compressed_footage_source_can_materialize_for_append(self):
        temp_dir = os.path.join(PROJECT_DIR, 'tmp_test_compressed_append')
        shutil.rmtree(temp_dir, ignore_errors=True)
        os.makedirs(temp_dir, exist_ok=True)
        materialized = None
        try:
            raw_path = os.path.join(temp_dir, 'raw.pttf')
            compressed_path = os.path.join(temp_dir, 'macro.pttf')
            store = FootageStore(raw_path, writable=True)
            try:
                store.append_frame(0.2, b'append-jpeg', [10, 20, 30, 40], [11, 22])
            finally:
                store.close()

            self.assertIsNotNone(export_footage_store(raw_path, compressed_path))
            materialized = copy_footage_source_to_temp(compressed_path)

            self.assertIsNotNone(materialized)
            self.assertTrue(is_temp_footage_path(materialized.path))
            self.assertEqual(materialized.frame_count(), 1)
            self.assertEqual(materialized.get_frame(0)['image'], b'append-jpeg')
        finally:
            if materialized:
                materialized_path = materialized.path
                materialized.close()
                delete_footage_store(materialized_path)
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_delete_footage_store_only_removes_owned_temp_files_by_default(self):
        temp_store = None
        temp_path = None
        temp_dir = os.path.join(PROJECT_DIR, 'tmp_test_footage_delete_guard')
        shutil.rmtree(temp_dir, ignore_errors=True)
        os.makedirs(temp_dir, exist_ok=True)
        try:
            temp_store = create_temp_footage_store([{'timestamp': 0.1, 'image': b'jpeg'}])
            temp_path = temp_store.path
            temp_store.close()

            normal_path = os.path.join(temp_dir, 'macro.pttf')
            normal_store = FootageStore(normal_path, writable=True)
            normal_store.close()

            self.assertTrue(is_temp_footage_path(temp_path))
            self.assertTrue(delete_footage_store(temp_path))
            self.assertFalse(os.path.exists(temp_path))

            self.assertFalse(is_temp_footage_path(normal_path))
            self.assertFalse(delete_footage_store(normal_path))
            self.assertTrue(os.path.exists(normal_path))
        finally:
            if temp_store:
                temp_store.close()
            if temp_path:
                delete_footage_store(temp_path)
            shutil.rmtree(temp_dir, ignore_errors=True)

    def test_capture_footage_frame_uses_selected_capture_rect(self):
        capture_rect = (10, 20, 310, 220)
        image = object()

        with mock.patch.object(footage, 'capture_footage_snapshot', return_value=(image, capture_rect)) as snapshot, \
             mock.patch.object(footage, 'encode_footage_snapshot', return_value=b'jpeg') as encode:
            result = footage.capture_footage_frame(return_source_rect=True, capture_rect=capture_rect)

        snapshot.assert_called_once_with(return_source_rect=True, capture_rect=capture_rect)
        encode.assert_called_once_with(image, cursor_position=None, capture_rect=capture_rect)
        self.assertEqual(result, (b'jpeg', capture_rect))

    def test_capture_footage_frame_fast_forwards_capture_rect(self):
        capture_rect = (-1920, 0, 0, 1080)

        with mock.patch.object(footage, 'capture_footage_frame', return_value=b'jpeg') as capture:
            result = footage.capture_footage_frame_fast(return_source_rect=True, capture_rect=capture_rect)

        capture.assert_called_once_with(
            cursor_position=None,
            return_source_rect=True,
            capture_rect=capture_rect,
        )
        self.assertEqual(result, b'jpeg')


if __name__ == '__main__':
    unittest.main()
