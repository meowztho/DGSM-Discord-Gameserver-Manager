"""Single source of truth for the DGSM release version.

Release automation compares this value with the pushed Git tag and the matching
docs/releases/RELEASE_NOTES_v<version>.md file, so bump it together with those
release artifacts. The module intentionally has no imports and reads no files.
"""

__version__ = "2.0.7"

VERSION = __version__
