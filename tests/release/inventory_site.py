"""An invented catalog. All inputs, unit prices, rankings and totals are fixture data."""

import threading
from contextlib import contextmanager
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

NAME = "book_inventory_intelligence"
NAMES = ["Mystery", "Historical Fiction", "Travel"]
SLUGS = ["mystery", "history", "travel"]
RATINGS = ["One", "Two", "Three", "Four", "Five"]
DETAILS = ["title", "category", "upc", "price_incl_tax", "price_excl_tax", "stock", "description"]
# UPC, title, inclusive and exclusive prices, stars, quantity.
BOOKS = [
    [("009", "Lost at Sea", 30.0, 29.99, 4, 10), ("004", "Two Clocks", 30.0, 28.0, 5, 11)],
    [("002", "The Archive", 30.0, 27.8, 5, 15), ("103", 'Café, "South"', 28.08, 25.0, 4, 14)],
    [("011", "Beyond", 20.45, 19.25, 1, 0), ("007", "River", 30.02, 28.6, 2, 2)],
]
for group, (prefix, extra) in enumerate(zip("MHT", [30, 24, 9], strict=True)):
    BOOKS[group].extend((f"{prefix}{i:02}", f"Volume {i}", 40.0, 39.0, 3, 0) for i in range(extra))

# Reverse the selector input so both row and summary order must follow the website.
A = dict(categories=NAMES[::-1], max_price=30, min_rating=4, min_stock=10)
B = dict(categories=["Travel"], max_price=100, min_rating=1, min_stock=0)
C = dict(categories=NAMES[:2], max_price=10, min_rating=5, min_stock=100)


def task(base):
    return dict(
        name=NAME,
        start_url=base + "/",
        allowed_domains=["127.0.0.1"],
        description="Collect book inventory and rank qualifying books by price, rating and UPC.",
        inventory=dict(
            categories=NAMES, category_path_prefix="/categories/", product_path_prefix="/products/"
        ),
    )


def proposal():
    return dict(
        status="draft",
        inventory=dict(
            category_links="nav a",
            listing=dict(
                area="main",
                rows="article",
                link="a",
                rating="p",
                rating_tokens=dict(zip(RATINGS, range(1, 6), strict=True)),
                next_selector="a.next",
                end_selector=".end",
                page_filename="page-{page}.html",
            ),
            detail={key: f".{key}" for key in DETAILS},
        ),
    )


def expected(base, case):
    groups = {"A": [0, 1, 2], "B": [2], "C": [0, 1]}[case]
    rows = []
    for group in groups:
        for upc, title, incl, excl, rating, stock in BOOKS[group]:
            rows.append(
                dict(
                    title=title,
                    category=NAMES[group],
                    upc=upc,
                    price_incl_tax=incl,
                    price_excl_tax=excl,
                    rating=rating,
                    stock=stock,
                    description="Part I. Part II.",
                    product_url=f"{base}/products/{upc}",
                    url_source="final_url" if upc == "011" else "canonical",
                )
            )
    ranking = {"A": ["103", "002", "004", "009"], "B": [r["upc"] for r in rows], "C": []}[case]
    by_upc = {r["upc"]: r for r in rows}
    summaries = [
        dict(
            category="Mystery", count=32, average_price=39.38, total_stock=21, inventory_value=630.0
        ),
        dict(
            category="Historical Fiction",
            count=26,
            average_price=39.16,
            total_stock=29,
            inventory_value=843.12,
        ),
        dict(
            category="Travel", count=11, average_price=37.32, total_stock=2, inventory_value=60.04
        ),
    ]
    total = {
        "A": dict(count=69, average_price=38.96, total_stock=52, inventory_value=1533.16),
        "B": dict(count=11, average_price=37.32, total_stock=2, inventory_value=60.04),
        "C": dict(count=58, average_price=39.28, total_stock=50, inventory_value=1473.12),
    }[case]
    return dict(
        categories=[dict(name=NAMES[i], url=f"{base}/categories/{SLUGS[i]}/") for i in groups],
        result=rows,
        filtered=[by_upc[key] for key in ranking],
        summary=[summaries[i] for i in groups],
        total=total,
        collection=dict(
            pages_read={"A": 5, "B": 1, "C": 4}[case],
            complete=True,
            stop_reason="end",
            listing_rows=len(rows),
            product_visits=len(rows),
            unique_upcs=len(rows),
        ),
    )


class Site:
    def __init__(self):
        self.requests = []
        self.scenarios = []
        self.mode = "normal"

    def html(self, path):
        if path == "/":
            if self.scenarios:
                self.mode = self.scenarios.pop(0)
            return (
                "<nav>"
                + "".join(
                    f'<a href="/categories/{slug}/">{name}</a>'
                    for slug, name in zip(SLUGS, NAMES, strict=True)
                )
                + "</nav>"
            )
        if path.startswith("/categories/"):
            group = SLUGS.index(path.split("/")[2])
            offset = 20 if path.endswith(".html") else 0
            books = BOOKS[group][offset : offset + 20]
            nav = (
                '<a class="next" href="page-2.html">More</a>'
                if len(BOOKS[group]) > offset + 20
                else '<p class="end">End</p>'
            )
            if self.mode == "loop":
                nav = '<a class="next" href="./">Again</a>'
            cards = ""
            for upc, title, _, _, rating, _ in books:
                href = "../../products/" + upc
                if self.mode == "outside":
                    href = "/other/" + upc
                token = {"broken": "Unknown", "ambiguous": "Three Five"}.get(
                    self.mode, RATINGS[rating - 1]
                )
                if self.mode == "missing":
                    token = ""
                attrs = "hidden" if self.mode == "hidden" else ""
                card = (
                    f'<article><a href="{href}">{escape(title)}</a>'
                    f'<p class="extra  {token} star" {attrs}>Stars</p></article>'
                )
                cards += card
                if self.mode == "duplicates" and upc == "011":
                    cards += card + card.replace("/011", "/alias")
            if self.mode == "empty":
                cards = '<div class="empty">No books</div>'
            return f"<main>{cards}</main>{nav}"
        if path == "/products/alias":
            path = "/products/011"
        for group, books in enumerate(BOOKS):
            for upc, title, incl, excl, _, qty in books:
                if path != "/products/" + upc:
                    continue
                head = f'<link rel="canonical" href="{path}">' if upc != "011" else ""
                if self.mode == "canonical":
                    head = '<link rel="canonical" href="/wrong">'
                stock = f"In stock ({qty} available)" if qty else "Out of stock"
                if self.mode == "stock":
                    stock = "Available"
                data = [
                    title,
                    NAMES[group],
                    upc,
                    f"£{incl:.2f}",
                    f"£{excl:.2f}",
                    stock,
                    "Part I.\n Part II.",
                ]
                body = "".join(
                    f'<div class="{k}">{escape(v)}</div>'
                    for k, v in zip(DETAILS, data, strict=True)
                )
                if self.mode == "assets":
                    body += '<img src="/photo.png">'
                if self.mode == "write":
                    body = "<script>fetch('/write',{method:'POST'})</script>" + body
                if self.mode == "navigate":
                    body = "<script>location.href='/outside'</script>" + body
                if self.mode == "long":
                    body = body.replace("Part I.", "z" * 4097)
                return head + "<body>" + body + "</body>"
        return None


@contextmanager
def serve():
    site = Site()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            site.requests.append((self.command, self.path))
            if site.mode == "redirect" and self.path.startswith("/products/"):
                self.send_response(302)
                self.send_header("Location", "/outside")
                self.end_headers()
                return
            content = site.html(self.path)
            if content is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(content.encode())

        def do_POST(self):
            site.requests.append((self.command, self.path))
            self.send_error(405)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        thread.start()
        try:
            yield site, f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
