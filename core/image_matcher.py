"""
Image Matcher - Core image matching engine using OpenCV template matching.

Provides template capture, saving, loading, and matching functionality
for the image_click action type.

Gracefully handles missing OpenCV dependency.
"""

import os
import logging
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# Try to import OpenCV - gracefully handle if not installed
try:
    import cv2
    CV2_AVAILABLE = True
except ImportError:
    CV2_AVAILABLE = False
    logger.warning(
        "OpenCV (cv2) not installed. Image matching features disabled. "
        "Install with: pip install opencv-python"
    )

# Try to import PIL for screen capture
try:
    from PIL import Image
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False
    logger.warning("Pillow (PIL) not installed. Screen capture disabled.")


# Default templates directory (relative to PyTinyTask folder)
PYTINYTASK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKSPACE_DIR = os.path.dirname(PYTINYTASK_DIR)
# When running inside an AppImage, user templates live in the writable
# data dir (PYTINYTASK_DATA_DIR), not in the read-only squashfs.
_DATA_DIR = os.environ.get("PYTINYTASK_DATA_DIR", PYTINYTASK_DIR)
TEMPLATES_DIR = os.path.join(_DATA_DIR, "templates")


def canonicalize_template_path(path: str) -> str:
    """Return a stable template reference suitable for serialization."""
    raw_path = str(path or '').strip().strip('"')
    if not raw_path:
        return ''

    expanded_path = os.path.expandvars(raw_path)
    normalized_path = os.path.normpath(expanded_path)
    if not normalized_path or normalized_path == '.':
        return ''

    if os.path.isabs(normalized_path):
        # Try making relative to the data dir first (writable user dir),
        # then fall back to the bundled app dir.
        for base in (_DATA_DIR, PYTINYTASK_DIR):
            try:
                rel_path = os.path.relpath(normalized_path, base)
                if rel_path and not rel_path.startswith('..') and not os.path.isabs(rel_path):
                    return rel_path.replace('\\', '/')
            except ValueError:
                pass

    return normalized_path.replace('\\', '/')


def resolve_template_path(path: str, templates_dir: str = None) -> Optional[str]:
    """Resolve a serialized template reference to an existing absolute path."""
    canonical_path = canonicalize_template_path(path)
    if not canonical_path:
        return None

    templates_root = os.path.normpath(templates_dir or TEMPLATES_DIR)
    candidates = []

    def add_candidate(candidate: str):
        if not candidate:
            return
        normalized_candidate = os.path.normpath(candidate)
        if normalized_candidate not in candidates:
            candidates.append(normalized_candidate)

    if os.path.isabs(canonical_path):
        add_candidate(canonical_path)
    else:
        # Look in the writable data dir first, then bundled app dir.
        add_candidate(os.path.join(_DATA_DIR, canonical_path))
        if _DATA_DIR != PYTINYTASK_DIR:
            add_candidate(os.path.join(PYTINYTASK_DIR, canonical_path))
        add_candidate(os.path.join(WORKSPACE_DIR, canonical_path))
        add_candidate(os.path.join(templates_root, os.path.basename(canonical_path)))

    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate

    return None


class ImageMatcher:
    """
    Finds template images on screen using OpenCV template matching.
    
    Methods:
        capture_screen(region=None) -> PIL.Image
        capture_template(region) -> PIL.Image
        find_template(template, search_region=None, confidence=0.8) -> (x, y, match_val) or None
        save_template(image, path=None) -> str
        load_template(path) -> PIL.Image
        is_available() -> bool
    """
    
    def __init__(self, templates_dir: str = None):
        """
        Initialize ImageMatcher.
        
        Args:
            templates_dir: Directory to store template images.
                          Defaults to PyTinyTask/templates/
        """
        self.templates_dir = templates_dir or TEMPLATES_DIR
        os.makedirs(self.templates_dir, exist_ok=True)
        self._template_cache = {}
    
    @staticmethod
    def is_available() -> bool:
        """Check if image matching is available (OpenCV + PIL installed)."""
        return CV2_AVAILABLE and PIL_AVAILABLE

    def clear_template_cache(self):
        """Clear any cached template images so future loads re-read from disk."""
        self._template_cache.clear()
    
    def capture_screen(self, region: Optional[Tuple[int, int, int, int]] = None) -> Optional['Image.Image']:
        """
        Capture the screen or a specific region.
        
        Args:
            region: (x1, y1, x2, y2) bounding box, or None for full screen.
            
        Returns:
            PIL.Image of the captured area, or None on failure.
        """
        if not PIL_AVAILABLE:
            logger.error("PIL not available for screen capture")
            return None
        
        try:
            from linuxio import screen
            return screen.grab(tuple(region) if region else None)
        except Exception as e:
            logger.error(f"Screen capture failed: {e}")
            return None
    
    def capture_template(self, region: Tuple[int, int, int, int]) -> Optional['Image.Image']:
        """
        Capture a screen region as a template image.
        
        Args:
            region: (x1, y1, x2, y2) bounding box of the region to capture.
            
        Returns:
            PIL.Image of the captured region, or None on failure.
        """
        return self.capture_screen(region)

    def find_template_path(
        self,
        template_path: str,
        search_region: Optional[Tuple[int, int, int, int]] = None,
        confidence: float = 0.88
    ) -> Optional[Tuple[int, int, float]]:
        """Load a template reference and run a single template search."""
        template = self.load_template(template_path)
        if template is None:
            return None
        return self.find_template(template, search_region, confidence)
    
    def find_template(
        self,
        template: 'Image.Image',
        search_region: Optional[Tuple[int, int, int, int]] = None,
        confidence: float = 0.88
    ) -> Optional[Tuple[int, int, float]]:
        """Find an image using the shared fast, full-resolution-verified engine."""
        if not CV2_AVAILABLE or not PIL_AVAILABLE:
            logger.error("OpenCV/Pillow are required for template matching")
            return None
        try:
            from core.vision_engine import VisionEngine
            return VisionEngine(self.templates_dir).find_template(
                template, search_region, confidence
            )
        except Exception as exc:
            logger.error("Template matching failed: %s", exc, exc_info=True)
            return None

    def save_template(self, image: 'Image.Image', path: str = None) -> str:
        """
        Save a template image to the templates directory.
        
        Args:
            image: PIL.Image to save.
            path: Filename or full path. If None, auto-generates name.
            
        Returns:
            Path to saved template file (relative to PyTinyTask dir).
        """
        os.makedirs(self.templates_dir, exist_ok=True)
        
        if path is None:
            # Auto-generate filename
            path = self._next_template_name()

        # Keep the physical destination the caller asked for; canonicalization
        # is only for the reference returned (and for simple relative names).
        expanded_path = os.path.expandvars(str(path))
        if os.path.isabs(expanded_path):
            full_path = expanded_path
        else:
            canonical_path = canonicalize_template_path(path)
            # If path is just a filename, prepend templates dir
            if not os.path.isabs(canonical_path) and os.sep not in canonical_path and '/' not in canonical_path:
                full_path = os.path.join(self.templates_dir, canonical_path)
            elif os.path.isabs(canonical_path):
                full_path = canonical_path
            else:
                full_path = os.path.join(PYTINYTASK_DIR, canonical_path)
        
        # Ensure .png extension
        if not full_path.lower().endswith('.png'):
            full_path += '.png'

        full_dir = os.path.dirname(full_path)
        if full_dir:
            os.makedirs(full_dir, exist_ok=True)
        
        try:
            image.save(full_path, 'PNG')
            self._template_cache.pop(os.path.normpath(full_path), None)
            logger.info(f"Template saved: {full_path}")

            return canonicalize_template_path(full_path)
                 
        except Exception as e:
            logger.error(f"Failed to save template: {e}")
            raise
    
    def load_template(self, path: str) -> Optional['Image.Image']:
        """
        Load a template image from file.
        
        Args:
            path: Path to template file (relative to PyTinyTask dir or absolute).
            
        Returns:
            PIL.Image or None if load fails.
        """
        if not PIL_AVAILABLE:
            logger.error("PIL not available")
            return None

        full_path = resolve_template_path(path, self.templates_dir)
        if full_path is None:
            logger.error(f"Template file not found: {canonicalize_template_path(path) or path}")
            return None

        normalized_full_path = os.path.normpath(full_path)

        try:
            cache_mtime = os.path.getmtime(normalized_full_path)
            cache_size = os.path.getsize(normalized_full_path)
        except OSError as e:
            logger.error(f"Failed to stat template: {e}")
            return None

        cached = self._template_cache.get(normalized_full_path)
        if cached and cached[0] == cache_mtime and cached[1] == cache_size:
            return cached[2].copy()

        try:
            with Image.open(normalized_full_path) as img:
                img.load()  # Force load into memory
                cached_image = img.copy()
            self._template_cache[normalized_full_path] = (cache_mtime, cache_size, cached_image)
            return cached_image.copy()
        except Exception as e:
            logger.error(f"Failed to load template: {e}")
            return None
    
    def _next_template_name(self) -> str:
        """Generate the next auto-incremented template filename."""
        existing = []
        if os.path.exists(self.templates_dir):
            for f in os.listdir(self.templates_dir):
                if f.startswith('template_') and f.endswith('.png'):
                    try:
                        num = int(f[9:-4])  # template_XXX.png
                        existing.append(num)
                    except ValueError:
                        pass
        
        next_num = max(existing, default=0) + 1
        return f"template_{next_num:03d}.png"
    
