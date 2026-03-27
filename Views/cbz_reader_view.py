from PIL import Image, ImageDraw

class CBZReaderView:
    def __init__(self, display):
        self.display = display

    def display_page(self, page_image, page_num=None, total_pages=None, cbz_filename=None):
        # Compose in L-mode so gray levels are preserved all the way to the 4-gray display.
        # Pasting into the shared 1-bit framebuffer would quantise to black/white immediately.
        canvas = Image.new("L", (self.display.width, self.display.height), 255)
        canvas.paste(page_image.convert("L"), (0, 0))

        draw = ImageDraw.Draw(canvas)

        # Draw footer
        footer_height = 36
        footer_y = self.display.height - footer_height
        draw.rectangle(
            [(0, footer_y), (self.display.width, self.display.height)],
            fill=255
        )

        footer_text = ""
        if cbz_filename:
            footer_text += cbz_filename
        if page_num is not None and total_pages is not None:
            footer_text += f" | Page {page_num + 1}/{total_pages}"

        draw.text(
            (20, footer_y + 8),
            footer_text,
            font=self.display.font_title,
            fill=0
        )

        # Progress bar: thin filled strip at the top edge of the footer
        if page_num is not None and total_pages and total_pages > 0:
            bar_width = max(1, int(self.display.width * (page_num + 1) / total_pages))
            draw.rectangle(
                [(0, footer_y), (bar_width, footer_y + 3)],
                fill=0
            )

        self.display.display_gray_direct(canvas)