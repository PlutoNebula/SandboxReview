import json
import sys
from urllib.parse import urldefrag, urljoin, urlsplit


def origin_of(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None:
        raise ValueError("请提供不含登录凭据的完整 HTTP 或 HTTPS 地址。")
    default_port = 443 if parts.scheme == "https" else 80
    return parts.scheme, parts.hostname, parts.port if parts.port is not None else default_port


def in_scope(url: str, origin: tuple[str, str, int]) -> bool:
    try:
        return origin_of(url) == origin
    except ValueError:
        return False


def inspect_page(url: str, allowed_url: str) -> dict:
    from playwright.sync_api import Error, sync_playwright

    origin = origin_of(allowed_url)
    if not in_scope(url, origin):
        raise ValueError("页面地址超出了起始站点的范围。")

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-dev-shm-usage"])
        try:
            context = browser.new_context(java_script_enabled=False, service_workers="block")
            page = context.new_page()
            redirects: list[str] = []

            def intercept(route):
                request = route.request
                if (request.method not in {"GET", "HEAD"} or not in_scope(request.url, origin)
                        or request.resource_type not in {"document", "stylesheet"}):
                    route.abort()
                    return
                main_document = request.is_navigation_request() and request.frame == page.main_frame
                if request.resource_type == "document" and not main_document:
                    route.abort()
                    return
                try:
                    response = route.fetch(max_redirects=0, timeout=10000)
                except Error:
                    route.abort()
                    return
                try:
                    location = response.headers.get("location")
                    if 300 <= response.status < 400 and location:
                        if main_document:
                            redirects.append(urljoin(request.url, location))
                        route.abort()
                    else:
                        route.fulfill(response=response)
                finally:
                    response.dispose()

            context.route("**/*", intercept)
            for _ in range(4):
                redirects.clear()
                try:
                    response = page.goto(url, wait_until="domcontentloaded", timeout=15000)
                except Error as error:
                    if not redirects:
                        raise ValueError(str(error).splitlines()[0]) from None
                    url = redirects[0]
                    if not in_scope(url, origin):
                        raise ValueError("页面重定向到了其他站点。") from None
                    page.close()
                    page = context.new_page()
                else:
                    break
            else:
                raise ValueError("页面重定向次数超出限制。")

            if not in_scope(page.url, origin):
                raise ValueError("页面地址超出了起始站点的范围。")
            page_data = page.evaluate("""() => {
                const clean = (value, limit) => value.replace(/\\s+/g, ' ').trim().slice(0, limit);
                const visible = (element) => element.getClientRects().length > 0;
                const main = document.querySelector('main, [role="main"]') || document.body;
                return {
                    title: clean(document.title, 180),
                    headings: Array.from(document.querySelectorAll('h1, h2, h3'))
                        .filter(visible).slice(0, 24)
                        .map(node => ({level: Number(node.tagName[1]), text: clean(node.innerText, 160)})),
                    text: clean(main?.innerText || '', 3500),
                    forms: document.forms.length,
                    tables: document.querySelectorAll('table').length,
                    links: Array.from(document.querySelectorAll('a[href]:not([download])'))
                        .filter(visible).slice(0, 120)
                        .map(node => ({label: clean(node.innerText || node.getAttribute('aria-label') || '', 120),
                                       url: node.href})),
                };
            }""")
            links = []
            seen = {urldefrag(page.url).url}
            for link in page_data.pop("links"):
                target = urldefrag(link["url"]).url
                if not link["label"] or len(target) > 1500 or target in seen or not in_scope(target, origin):
                    continue
                seen.add(target)
                links.append({"label": link["label"], "url": target})
                if len(links) == 20:
                    break
            return {**page_data, "url": page.url, "http_status": response.status if response else None, "links": links}
        finally:
            browser.close()


if __name__ == "__main__":
    try:
        print(json.dumps(inspect_page(sys.argv[1], sys.argv[2])))
    except ValueError as error:
        sys.exit(str(error))
