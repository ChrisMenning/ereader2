import threading
from ebooklib import epub, ITEM_DOCUMENT
from PIL import Image, ImageDraw, ImageFont
from Views.epub_reader_view import EpubReaderView
from Views.Components.radio_button import draw_radio_button
from bs4 import BeautifulSoup, NavigableString, Tag

BLOCK_TAGS = ("p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "pre", "div", "table")

class EpubReaderController:
    def __init__(self, display, book_path):
        self.display = display
        self.book = epub.read_epub(book_path)
        self.view = EpubReaderView(display)
        self.current_page = 0
        self.toc = []
        self.toc_selected_index = 0
        self.pages = []
        self.current_chapter_index = 0
        self.chapter_cache = {}
        self._chapter_title_cache = {}  # {chapter_index: title_string}
        self._page_cache = {}  # {index: image}
        self._cache_thread = None
        self._cache_start = 0
        self._cache_end = 0
        self.CACHE_SIZE = 50
        self._cache_lock = threading.Lock()
        self._cache_stop_event = threading.Event()
        # Cache document items to avoid rebuilding the list on every access
        self._doc_items = [item for item in self.book.get_items_of_type(ITEM_DOCUMENT)]
        # Load fonts once to avoid repeated disk I/O per chapter
        self.font_normal = self.display.font_title
        self.font_heading = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 28)
        self.font_subheading = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 22)
        try:
            self.font_blockquote = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf", 16)
        except OSError:
            self.font_blockquote = self.font_normal
        self.font_table = self.font_normal

        # Load only the first chapter — remaining chapters are loaded on demand
        self.pages = self._extract_pages()
        self._cache_end = min(self.CACHE_SIZE, len(self.pages))
        # Load first page synchronously
        self._page_cache[self.current_page] = self.pages[self.current_page]
        # Start background cache
        self._start_cache_thread(self._cache_start, self._cache_end)

    def _extract_pages(self):
        """Paginate only the first chapter. Subsequent chapters are loaded lazily."""
        items = self._doc_items
        if not items:
            return [self._render_text_to_image("No content")]
        text = items[0].get_content().decode("utf-8", errors="ignore")
        pages = self.paginate_html(text)
        self.chapter_cache[0] = pages
        return pages if pages else [self._render_text_to_image("No content")]

    def _render_text_to_image(self, html):
        # This is now only used for fallback
        img = Image.new("1", (self.display.width, self.display.height), 255)
        draw = ImageDraw.Draw(img)
        draw.text((20, 20), html, font=self.display.font_title, fill=0)
        return img

    def paginate_html(self, html):
        soup = BeautifulSoup(html, "html.parser")
        font_normal = self.font_normal
        font_heading = self.font_heading
        font_subheading = self.font_subheading
        font_blockquote = self.font_blockquote
        font_table = self.font_table

        # Single reusable draw object for all text measurement — avoids creating
        # a new Image + ImageDraw per word (which was thousands of allocations per chapter)
        _measure_draw = ImageDraw.Draw(Image.new("1", (1, 1)))

        x_margin = 20
        y_margin = 20
        line_spacing = 8
        max_width = self.display.width - 2 * x_margin
        max_height = self.display.height - 2 * y_margin

        blocks = soup.find_all(BLOCK_TAGS)
        filtered = []
        for b in blocks:
            if any((ancestor.name in BLOCK_TAGS) for ancestor in b.parents if isinstance(ancestor, Tag)):
                parent = b.find_parent(BLOCK_TAGS)
                if parent and parent is not b and parent.name != "body":
                    continue
            filtered.append(b)
        if not filtered:
            body = soup.body or soup
            for child in body.children:
                if isinstance(child, Tag):
                    filtered.append(child)

        # Pagination logic
        pages = []
        lines = []
        y = y_margin

        def flush_page():
            nonlocal lines, y
            img = Image.new("1", (self.display.width, self.display.height), 255)
            draw = ImageDraw.Draw(img)
            for line in lines:
                txt, font, x, y_pos = line
                draw.text((x, y_pos), txt, font=font, fill=0)
            pages.append(img)
            lines = []
            y = y_margin

        def wrap_text(text, font, x_start):
            """Word-wrap `text` into `lines`, flushing pages as needed."""
            nonlocal y
            words = text.split()
            current = ""
            for word in words:
                test = current + " " + word if current else word
                bbox = _measure_draw.textbbox((0, 0), test, font=font)
                if bbox[2] - bbox[0] > max_width and current:
                    bbox_c = _measure_draw.textbbox((0, 0), current, font=font)
                    h_c = bbox_c[3] - bbox_c[1]
                    if y + h_c > max_height and lines:
                        flush_page()
                    lines.append((current, font, x_start, y))
                    y += h_c + line_spacing
                    current = word
                else:
                    current = test
            if current:
                bbox_c = _measure_draw.textbbox((0, 0), current, font=font)
                h_c = bbox_c[3] - bbox_c[1]
                if y + h_c > max_height and lines:
                    flush_page()
                lines.append((current, font, x_start, y))
                y += h_c + line_spacing
            y += line_spacing  # inter-block gap

        for blk in filtered:
            block_text = blk.get_text(separator=" ", strip=True)
            if not block_text:
                continue

            # Headings (word-wrapped so long titles don't overflow the display)
            if blk.name == "h1":
                wrap_text(block_text, font_heading, x_margin)
                y += line_spacing  # extra gap after heading

            elif blk.name in ["h2", "h3"]:
                wrap_text(block_text, font_subheading, x_margin)
                y += line_spacing  # extra gap after heading

            elif blk.name == "blockquote":
                wrap_text(block_text, font_blockquote, x_margin + 30)

            elif blk.name == "table":
                # Render table rows as lines
                for tr in blk.find_all("tr"):
                    row_text = " | ".join(td.get_text(separator=" ", strip=True) for td in tr.find_all("td"))
                    bbox = _measure_draw.textbbox((0, 0), row_text, font=font_table)
                    h = bbox[3] - bbox[1]
                    if y + h > max_height and lines:
                        flush_page()
                    lines.append((row_text, font_table, x_margin + 10, y))
                    y += h + line_spacing
                y += line_spacing

            else:
                # Paragraphs and other blocks, with word wrapping
                wrap_text(block_text, font_normal, x_margin)

        if lines:
            flush_page()

        return pages

    def _preload_pages(self, start, end, stop_event=None):
        for i in range(start, end):
            if stop_event and stop_event.is_set():
                return
            if 0 <= i < len(self.pages) and i not in self._page_cache:
                with self._cache_lock:
                    self._page_cache[i] = self.pages[i]
        with self._cache_lock:
            for k in list(self._page_cache.keys()):
                if k < start or k >= end:
                    del self._page_cache[k]

    def _start_cache_thread(self, start, end):
        if self._cache_thread and self._cache_thread.is_alive():
            self._cache_stop_event.set()  # signal the running thread to abort
        self._cache_stop_event = threading.Event()
        stop_event = self._cache_stop_event
        def cache_worker():
            self._preload_pages(start, end, stop_event)
        self._cache_thread = threading.Thread(target=cache_worker, daemon=True)
        self._cache_thread.start()

    def show_page(self):
        # Check if current page is outside cache window
        if not (self._cache_start <= self.current_page < self._cache_end):
            self._cache_start = (self.current_page // self.CACHE_SIZE) * self.CACHE_SIZE
            self._cache_end = min(self._cache_start + self.CACHE_SIZE, len(self.pages))
            self._start_cache_thread(self._cache_start, self._cache_end)
        # If not cached, load synchronously
        if self.current_page not in self._page_cache:
            page = self.pages[self.current_page]
            with self._cache_lock:
                self._page_cache[self.current_page] = page
        # Get book title robustly (constant across all pages)
        book_title = ""
        dc_meta = self.book.metadata.get("DC", {})
        if "title" in dc_meta and dc_meta["title"]:
            title_meta = dc_meta["title"][0]
            book_title = title_meta[0] if isinstance(title_meta, tuple) else title_meta
        elif hasattr(self.book, "title"):
            book_title = self.book.title
        # Chapter title: resolved once per chapter and cached to avoid repeated HTML parsing
        if self.current_chapter_index not in self._chapter_title_cache:
            items = self._doc_items
            chapter_title = ""
            if 0 <= self.current_chapter_index < len(items):
                soup = BeautifulSoup(items[self.current_chapter_index].get_content(), "html.parser")
                h1 = soup.find("h1")
                h2 = soup.find("h2")
                if h1 and h1.text.strip():
                    chapter_title = h1.text.strip()
                elif h2 and h2.text.strip():
                    chapter_title = h2.text.strip()
                else:
                    section = soup.find("section")
                    if section and section.get("title"):
                        chapter_title = section.get("title")
            self._chapter_title_cache[self.current_chapter_index] = chapter_title
        chapter_title = self._chapter_title_cache[self.current_chapter_index]
        self.view.display_page(
            self._page_cache[self.current_page],
            book_title=book_title,
            chapter_title=chapter_title,
            page_num=self.current_page,
            total_pages=len(self.pages),
            book_total_pages=None  # Pass None, disables book page count in footer
        )

    def next_page(self):
        if self.pages and self.current_page < len(self.pages) - 1:
            self.current_page += 1
            self.show_page()
        else:
            # At last page of chapter, try to advance to next chapter
            if self._find_next_chapter() is not None:
                print("[DEBUG] At end of chapter, advancing to next chapter.")
                self.load_chapter(self.current_chapter_index)  # uses cache
                self.current_page = 0
                self._page_cache.clear()
                self._cache_start = 0
                self._cache_end = min(self.CACHE_SIZE, len(self.pages))
                self._page_cache[0] = self.pages[0]
                self._start_cache_thread(self._cache_start, self._cache_end)
                self.show_page()
            else:
                print("[DEBUG] Already at last page and last chapter.")

    def prev_page(self):
        if self.pages and self.current_page > 0:
            self.current_page -= 1
            self.show_page()
        else:
            # At first page of chapter, try to go to previous chapter
            if self._find_prev_chapter() is not None:
                print("[DEBUG] At first page, returning to previous chapter.")
                self.load_chapter(self.current_chapter_index)  # uses cache
                self.current_page = len(self.pages) - 1
                self._page_cache.clear()
                self._cache_start = max(0, self.current_page - self.CACHE_SIZE + 1)
                self._cache_end = self.current_page + 1
                self._page_cache[self.current_page] = self.pages[self.current_page]
                self._start_cache_thread(self._cache_start, self._cache_end)
                self.show_page()
            else:
                print("[DEBUG] Already at first page and first chapter.")

    def _find_next_chapter(self):
        print(f"[DEBUG] Finding next chapter from index {self.current_chapter_index}")
        items = self._doc_items
        if self.current_chapter_index + 1 < len(items):
            self.current_chapter_index += 1
            return items[self.current_chapter_index]
        return None

    def _find_prev_chapter(self):
        print(f"[DEBUG] Finding previous chapter from index {self.current_chapter_index}")
        items = self._doc_items
        if self.current_chapter_index > 0:
            self.current_chapter_index -= 1
            return items[self.current_chapter_index]
        return None

    def _find_toc_item(self):
        print(f"[DEBUG] Finding TOC item")
        for item in self._doc_items:
            if "toc" in item.get_name().lower() or "index" in item.get_name().lower():
                return item
        return None

    def get_toc(self):
        toc_item = self._find_toc_item()
        if not toc_item:
            return []
        soup = BeautifulSoup(toc_item.get_content(), "html.parser")
        toc_links = []
        for a in soup.select("nav[epub\\:type='toc'] a"):
            toc_links.append({
                "title": a.text.strip(),
                "href": a.get("href")
            })
        return toc_links

    def show_toc(self):
        self.toc = self.get_toc()
        self.toc_selected_index = 0
        self._render_toc()

    def _render_toc(self):
        self.display.clear_framebuffer()
        y = 10
        for i, entry in enumerate(self.toc):
            selected = (i == self.toc_selected_index)
            radio_x = 20
            radio_y = y + 12
            radio_radius = 10
            draw_radio_button(self.display.draw, (radio_x, radio_y), radio_radius, selected)  # Use component
            self.display.draw.text((radio_x + 2 * radio_radius + 8, y), entry["title"], fill=0)
            y += 32
        self.display.update_display()

    def toc_next(self):
        if self.toc_selected_index < len(self.toc) - 1:
            self.toc_selected_index += 1
            print(f"[DEBUG] TOC selection moved to {self.toc_selected_index}")
            self._render_toc()

    def toc_prev(self):
        if self.toc_selected_index > 0:
            self.toc_selected_index -= 1
            print(f"[DEBUG] TOC selection moved to {self.toc_selected_index}")
            self._render_toc()

    def toc_select(self):
        href = self.toc[self.toc_selected_index]["href"]
        self.jump_to_chapter(href)

    def jump_to_chapter(self, href):
        href_base = href.split("#")[0]  # strip fragment identifier
        items = self._doc_items
        for idx, item in enumerate(items):
            if item.get_name().endswith(href_base):
                text = item.get_content().decode("utf-8", errors="ignore")
                self.pages = self.paginate_html(text)
                self.current_page = 0
                self.current_chapter_index = idx  # Set the current chapter index
                print(f"[DEBUG] Jumped to chapter: {href}, total pages: {len(self.pages)}")
                self.show_page()
                break

    def load_chapter(self, chapter_index):
        if chapter_index in self.chapter_cache:
            self.pages = self.chapter_cache[chapter_index]
        else:
            items = self._doc_items
            chapter_item = items[chapter_index]
            text = chapter_item.get_content().decode("utf-8", errors="ignore")
            pages = self.paginate_html(text)
            self.chapter_cache[chapter_index] = pages
            self.pages = pages