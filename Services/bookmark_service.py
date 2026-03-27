import json
import os

BOOKMARK_FILE = "bookmark.json"

class BookmarkService:
    """Stores one bookmark per book, keyed by filename."""

    def __init__(self):
        self.bookmarks = {}
        self._load_bookmarks()

    def _load_bookmarks(self):
        if os.path.exists(BOOKMARK_FILE):
            try:
                with open(BOOKMARK_FILE, "r") as f:
                    data = json.load(f)
                    # Each value is stored as a list; restore as tuple.
                    self.bookmarks = {k: tuple(v) for k, v in data.items()}
            except Exception:
                self.bookmarks = {}

    def _save_bookmarks(self):
        try:
            with open(BOOKMARK_FILE, "w") as f:
                json.dump({k: list(v) for k, v in self.bookmarks.items()}, f)
        except Exception:
            pass

    def place_bookmark(self, book_filename, chapter_index, page_index):
        self.bookmarks[book_filename] = (chapter_index, page_index)
        self._save_bookmarks()

    def get_bookmark(self, book_filename):
        return self.bookmarks.get(book_filename)

    def has_bookmark(self, book_filename):
        return book_filename in self.bookmarks