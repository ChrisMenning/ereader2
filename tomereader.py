import os
import sys
import json
import base64
import threading
import time
from PIL import Image
import io
from ebooklib import epub, ITEM_DOCUMENT

from Configs.rotary_encoder_input import CLK, DT, SW, GPIO, setup_encoder
from Configs.epaper_display_output import EPaperDisplay
from Views.library_view import LibraryView
from Controllers.epub_reader_controller import EpubReaderController
from Views.epub_reader_view import EpubReaderView
from Views.reader_modal_view import ReaderModalView
from Services.bookmark_service import BookmarkService
from Controllers.cbz_reader_controller import CBZReaderController
from Views.cbz_reader_view import CBZReaderView
from Views.splash_screen_view import SplashScreenView

sys.path.append('/home/mcmudgeon/e-Paper/RaspberryPi_JetsonNano/python/lib')

EBOOKS_DIR = "ebooks"
THUMB_SIZE = 64
METADATA_CACHE_FILE = os.path.join(EBOOKS_DIR, ".cache.json")
INACTIVITY_SLEEP_SECS = 300  # auto-sleep after 5 minutes of no input


def extract_cover(book):
    """
    Extract the EPUB cover image using ebooklib.
    Returns a PIL.Image or None.
    """
    cover_item = None

    for item in book.get_items():
        # Check for image type and "cover" in name
        if hasattr(item, "media_type") and item.media_type.startswith("image/"):
            if "cover" in item.get_name().lower():
                cover_item = item
                break

    if not cover_item:
        return None

    try:
        return Image.open(io.BytesIO(cover_item.get_content()))
    except Exception:
        return None


def _load_ebook_cache():
    if os.path.exists(METADATA_CACHE_FILE):
        try:
            with open(METADATA_CACHE_FILE, "r") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_ebook_cache(cache):
    try:
        with open(METADATA_CACHE_FILE, "w") as f:
            json.dump(cache, f)
    except Exception:
        pass


def get_ebooks_list():
    cache = _load_ebook_cache()
    books = []
    cache_updated = False

    for filename in os.listdir(EBOOKS_DIR):
        full = os.path.join(EBOOKS_DIR, filename)
        if not os.path.isfile(full):
            continue
        ext = filename.lower().split('.')[-1]
        if ext not in ("epub", "cbz"):
            continue

        mtime = str(os.path.getmtime(full))
        entry = cache.get(filename)
        if entry and entry.get("mtime") == mtime:
            # Use cached metadata — no disk parsing required
            title = entry["title"]
            thumb_b64 = entry.get("thumbnail", "")
            if thumb_b64:
                try:
                    cover = Image.open(io.BytesIO(base64.b64decode(thumb_b64))).convert("L")
                except Exception:
                    cover = Image.new("L", (THUMB_SIZE, THUMB_SIZE), 255)
            else:
                cover = Image.new("L", (THUMB_SIZE, THUMB_SIZE), 255)
        else:
            # Parse file and populate cache entry
            title = os.path.splitext(filename)[0]
            cover = None
            if ext == "epub":
                try:
                    book = epub.read_epub(full)
                    dc_titles = book.metadata.get("DC", {}).get("title")
                    if dc_titles:
                        title_meta = dc_titles[0]
                        title = title_meta[0] if isinstance(title_meta, tuple) else title_meta
                    cover = extract_cover(book)
                    if cover:
                        cover = cover.resize((THUMB_SIZE, THUMB_SIZE)).convert("L")
                except Exception:
                    cover = None
            elif ext == "cbz":
                try:
                    import zipfile
                    with zipfile.ZipFile(full, 'r') as archive:
                        image_files = sorted([
                            f for f in archive.namelist()
                            if f.lower().endswith(('.png', '.jpg', '.jpeg', '.bmp', '.gif'))
                        ])
                        if image_files:
                            with archive.open(image_files[0]) as file:
                                img = Image.open(file).convert("L")
                                cover = img.resize((THUMB_SIZE, THUMB_SIZE))
                except Exception:
                    cover = None
            if not cover:
                cover = Image.new("L", (THUMB_SIZE, THUMB_SIZE), 255)

            thumb_buf = io.BytesIO()
            cover.save(thumb_buf, format="PNG")
            cache[filename] = {
                "mtime": mtime,
                "title": title,
                "thumbnail": base64.b64encode(thumb_buf.getvalue()).decode("ascii"),
            }
            cache_updated = True

        books.append({
            "filename": filename,
            "path": full,
            "title": title,
            "thumbnail": cover,
            "type": ext
        })

    if cache_updated:
        _save_ebook_cache(cache)

    books.sort(key=lambda b: b["title"].lower())
    return books


def main():
    setup_encoder()
    display = EPaperDisplay()
    splash_view = SplashScreenView(display)
    splash_view.show()
    time.sleep(2)  # Show splash for 2 seconds

    library_view = LibraryView(display)
    modal_view = ReaderModalView(display)
    bookmark_service = BookmarkService()

    ebooks = []
    selected_index = 0
    last_clk_state = GPIO.input(CLK)
    last_sw_state = GPIO.input(SW)
    in_reader = False
    in_toc = False
    in_modal = False
    modal_selected = 0
    reader_controller = None
    selected_book = None
    last_active = time.time()
    display_asleep = False

    def render_library_view():
        library_view.display_library(ebooks, selected_index)

    # Load ebooks in a background thread
    def load_books():
        nonlocal ebooks
        ebooks = get_ebooks_list()
        render_library_view()

    threading.Thread(target=load_books, daemon=True).start()

    try:
        while True:
            clk_state = GPIO.input(CLK)
            dt_state = GPIO.input(DT)
            sw_state = GPIO.input(SW)

            # Inactivity detection: wake display on any input, sleep on prolonged idle
            input_now = (clk_state == 0 and last_clk_state == 1) or (sw_state == 0 and last_sw_state == 1)
            if input_now:
                last_active = time.time()
                if display_asleep:
                    display_asleep = False
                    display.ensure_full_mode()
                    if in_reader and reader_controller:
                        reader_controller.show_page()
                    else:
                        render_library_view()
                    last_clk_state = clk_state
                    last_sw_state = sw_state
                    time.sleep(0.05)
                    continue  # consume this event so wake doesn't also trigger an action
            elif not display_asleep and time.time() - last_active > INACTIVITY_SLEEP_SECS:
                display.sleep()
                display_asleep = True

            # Modal navigation
            if in_modal:
                if clk_state == 0 and last_clk_state == 1:
                    if dt_state == 1:
                        modal_selected = (modal_selected - 1) % len(modal_view.get_options())
                    else:
                        modal_selected = (modal_selected + 1) % len(modal_view.get_options())
                    # Partial refresh for modal radio buttons
                    modal_view.partial_refresh_radio_buttons(len(modal_view.get_options()), modal_selected)
                if sw_state == 0 and last_sw_state == 1:
                    option = modal_view.get_options()[modal_selected]
                    print(f"[MODAL] Selected: {option}")
                    if option == "Place Bookmark":
                        if selected_book["type"] == "epub":
                            bookmark_service.place_bookmark(selected_book["filename"], reader_controller.current_chapter_index, reader_controller.current_page)
                            print(f"[MODAL] Bookmark placed at chapter {reader_controller.current_chapter_index}, page {reader_controller.current_page}")
                        elif selected_book["type"] == "cbz":
                            bookmark_service.place_bookmark(selected_book["filename"], None, reader_controller.current_page)
                            print(f"[MODAL] Bookmark placed at page {reader_controller.current_page}")
                    elif option == "Go to Bookmark" and bookmark_service.has_bookmark(selected_book["filename"]):
                        chapter_idx, page_idx = bookmark_service.get_bookmark(selected_book["filename"])
                        display.ensure_full_mode()  # Switch to full update mode before showing page
                        if selected_book["type"] == "epub":
                            reader_controller.current_chapter_index = chapter_idx
                            reader_controller.load_chapter(chapter_idx)
                            reader_controller.current_page = page_idx
                            reader_controller.show_page()
                            print(f"[MODAL] Jumped to bookmark at chapter {chapter_idx}, page {page_idx}")
                        elif selected_book["type"] == "cbz":
                            reader_controller.current_page = page_idx
                            reader_controller.show_page()
                            print(f"[MODAL] Jumped to bookmark at page {page_idx}")
                    elif option == "Back to Library":
                        in_reader = False
                        in_toc = False
                        display.init_display()         # Ensure full update mode and clear framebuffer
                        render_library_view()          # Redraw the full library view
                        # Do NOT call display.init_display() again after this, as it would clear the library view
                        in_modal = False
                        modal_selected = 0
                        continue  # Skip the rest of the modal close logic for this case
                    # Cancel or after any action, close modal
                    in_modal = False
                    modal_selected = 0
                    if in_reader and not in_toc:
                        reader_controller.show_page()
                    # Switch back to full-refresh mode (only reinits hardware if partial was used)
                    display.ensure_full_mode()
                last_clk_state = clk_state
                last_sw_state = sw_state
                time.sleep(0.01)
                continue

            # Encoder navigation (partial refresh for selection change)
            if clk_state == 0 and last_clk_state == 1:
                if not in_reader:
                    prev_index = selected_index
                    if dt_state == 1:
                        print("[ENCODER] Turned clockwise (Up/Back)")
                        selected_index = (selected_index - 1) % len(ebooks) if ebooks else 0
                    else:
                        print("[ENCODER] Turned counter-clockwise (Down/Next)")
                        selected_index = (selected_index + 1) % len(ebooks) if ebooks else 0
                    # Only update radio buttons if selection changed
                    if ebooks and selected_index != prev_index:
                        library_view.partial_refresh_radio_buttons(ebooks, selected_index, prev_index)
                elif in_toc:
                    if dt_state == 1:
                        print("[ENCODER] Turned clockwise (Up/Back)")
                        reader_controller.toc_prev()
                    else:
                        print("[ENCODER] Turned counter-clockwise (Down/Next)")
                        reader_controller.toc_next()
                else:
                    if dt_state == 1:
                        print("[ENCODER] Turned clockwise (Up/Back)")
                        reader_controller.prev_page()
                    else:
                        print("[ENCODER] Turned counter-clockwise (Down/Next)")
                        reader_controller.next_page()

            # Button press to open reader or modal (full refresh before opening)
            if not in_reader and sw_state == 0 and last_sw_state == 1:
                selected_book = ebooks[selected_index]
                print("Opening book:", selected_book["title"])
                book_path = selected_book["path"]
                library_view.display_library(ebooks, selected_index)  # Full refresh

                display.init_display()  

                if selected_book["type"] == "epub":
                    reader_controller = EpubReaderController(display, book_path)
                    reader_controller.show_toc()
                    in_reader = True
                    in_toc = True
                elif selected_book["type"] == "cbz":
                    reader_controller = CBZReaderController(display, book_path)
                    reader_controller.show_page()
                    in_reader = True
                    in_toc = False
            elif in_toc and sw_state == 0 and last_sw_state == 1:
                reader_controller.toc_select()
                in_toc = False  # Exit TOC mode after selection
            elif in_reader and not in_toc and sw_state == 0 and last_sw_state == 1:
                in_modal = True
                modal_selected = 0
                modal_view.show_modal(modal_selected)

            last_clk_state = clk_state
            last_sw_state = sw_state
            time.sleep(0.01)

    except KeyboardInterrupt:
        print("Exiting Tome Reader...")
    finally:
        display.clear()
        display.sleep()
        GPIO.cleanup()


if __name__ == "__main__":
    main()
