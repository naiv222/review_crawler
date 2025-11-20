import argparse
import csv
import re
import time
from typing import List, Dict, Optional

from playwright.sync_api import Playwright, sync_playwright, Page, BrowserContext


# 공통 유틸
def wait_for_network_idle(page: Page, timeout_ms: int = 3000) -> None:
    """
    네트워크 idle 상태까지 기다리는 유틸.
    """
    try:
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_load_state("networkidle", timeout=timeout_ms)
    except Exception:
        # networkidle 안 잡혀도 크리티컬하지 않으니 무시
        pass


def extract_pcode_from_url(url: str) -> Optional[str]:
    """
    URL에서 pcode=숫자 추출
    """
    if not url:
        return None
    m = re.search(r"pcode=(\d+)", url)
    return m.group(1) if m else None


# 카테고리 페이지네이션 (리스트용)
def go_category_page(page: Page, target_page: int) -> bool:
    """
    카테고리 리스트 페이지에서 target_page로 이동.
    movePage() → 번호 클릭 → 없으면 > 클릭 → 번호 클릭
    구조 순서로 처리.
    """

    # 1) movePage 직접 호출
    try:
        if page.evaluate("typeof movePage === 'function'"):
            print(f"[카테고리] movePage({target_page}) 직접 호출")
            page.evaluate(f"movePage({target_page})")
            wait_for_network_idle(page)
            return True
    except Exception:
        pass

    # 내부 헬퍼: 실제 보이는 페이지 번호 중 target_page 클릭
    def try_click_page_number() -> bool:
        # 다양한 구조 지원
        selectors = [
            ".num_nav_wrap .number_wrap a.num",
            ".num_nav_wrap a.num",
            ".num_nav a.num",
            ".num_nav_wrap .number_wrap a",   # class 없는 숫자
        ]

        for sel in selectors:
            btns = page.locator(sel)
            count = btns.count()
            if count == 0:
                continue

            for i in range(count):
                text = btns.nth(i).inner_text().strip()
                if text.isdigit() and int(text) == target_page:
                    print(f"[카테고리] 페이지 번호 {target_page} 클릭 (selector={sel})")
                    btns.nth(i).click()
                    wait_for_network_idle(page)
                    return True
        return False

    # 2) 현재 보이는 페이지 번호에서 먼저 시도
    if try_click_page_number():
        return True

    # 3) 번호가 안 보임 → 다음 그룹 버튼 클릭 ('>' 버튼)
    next_selectors = [
        ".num_nav_wrap .edge_nav.nav_next",
        ".num_nav .edge_nav.nav_next",
        "a.edge_nav.nav_next",
    ]

    for sel in next_selectors:
        next_btn = page.locator(sel)
        if next_btn.count() > 0:
            print(f"[카테고리] target={target_page} → 다음 그룹 이동 시도 (selector={sel})")
            next_btn.first.click()
            wait_for_network_idle(page)

            # 다시 시도
            if try_click_page_number():
                return True

    print(f"[카테고리] {target_page} 페이지 이동 실패")
    return False


# 상품 리스트에서 상품 URL 가져오기
def parse_product_list(page: Page, max_items_per_page: Optional[int] = None) -> List[str]:
    """
    카테고리 페이지에서 상품 상세(info) URL 목록을 추출.
    - main_prodlist / product_list / li.prod_item / p.prod_name a[name='productName']
    """
    product_links: List[str] = []

    items = page.locator(".main_prodlist.main_prodlist_list ul.product_list > li.prod_item")
    item_count = items.count()
    print(f"[리스트] 이 페이지에서 상품 {item_count}개 발견")

    for i in range(item_count):
        if max_items_per_page is not None and len(product_links) >= max_items_per_page:
            break

        item = items.nth(i)
        # 상품명 링크 (info/?pcode=..)
        name_link = item.locator("p.prod_name a[name='productName']")
        if name_link.count() == 0:
            # name 속성이 없는 경우 대비해서 fallback
            name_link = item.locator("p.prod_name a[href*='prod.danawa.com/info']")

        if name_link.count() == 0:
            continue

        url = name_link.first.get_attribute("href")
        if url and url.startswith("/"):
            # 상대경로인 경우 절대 URL로 가정
            url = "https://prod.danawa.com" + url

        if url:
            product_links.append(url)

    print(f"[리스트] 추출한 상품 URL 수: {len(product_links)}")
    return product_links


# '다른 구성' 옵션 수집
def get_variant_links(page: Page) -> List[Dict]:
    """
    상품 상세 페이지에서 '다른 구성' 옵션 리스트 추출.
    return: [
        {
          "spec": "10개",
          "url": "https://prod.danawa.com/info/?pcode=...",
          "pcode": "74974811",
          "is_default": True/False
        },
        ...
    ]
    """
    results: List[Dict] = []

    container = page.locator("#bundleProductListArea ul.list__variant-selector li.list-item")
    count = container.count()
    if count == 0:
        return results

    for i in range(count):
        li = container.nth(i)
        class_attr = li.get_attribute("class") or ""
        is_default = "is-active" in class_attr

        spec = None
        if li.locator(".text__spec").count() > 0:
            spec = li.locator(".text__spec").inner_text().strip()

        link = li.locator("a.link__full")
        if link.count() == 0:
            continue

        url = link.first.get_attribute("href")
        if url and url.startswith("/"):
            url = "https://prod.danawa.com" + url

        pcode = extract_pcode_from_url(url)

        results.append(
            {
                "spec": spec,
                "url": url,
                "pcode": pcode,
                "is_default": is_default,
            }
        )

    print(f"[옵션] '다른 구성' 옵션 {len(results)}개 발견")
    return results


# 리뷰 페이지네이션 (리뷰 전용)
def get_review_last_page(page: Page) -> int:
    """
    리뷰 페이지네이션에서 마지막 페이지 번호를 계산.
    .common_paginate .page_nav_area .page_num 들의 숫자 최대값
    """
    nums = page.locator(".common_paginate .page_nav_area .page_num")
    cnt = nums.count()
    if cnt == 0:
        # 페이지네이션 자체가 없으면 1페이지로 간주
        return 1

    max_page = 1
    for i in range(cnt):
        txt = nums.nth(i).inner_text().strip()
        if txt.isdigit():
            val = int(txt)
            if val > max_page:
                max_page = val

    return max_page or 1


def go_review_page(page: Page, page_num: int) -> bool:
    """
    Danawa 리뷰 페이지네이션:
    1) 현재 보이는 페이지 번호(a.page_num)의 텍스트로 직접 찾기
    2) 텍스트 버튼이 없는 경우 → data-pagenumber 속성을 가진 요소로 찾기
    3) 그래도 없으면 nav_edge_next (다음>) 버튼 클릭 후 재시도
    """

    # 1) 텍스트로 되어 있는 페이지 번호 찾기
    def try_click_text_number() -> bool:
        nums = page.locator(".common_paginate .page_nav_area .page_num")
        count = nums.count()
        for i in range(count):
            txt = nums.nth(i).inner_text().strip()
            if txt.isdigit() and int(txt) == page_num:
                print(f"[리뷰] {page_num} 페이지로 이동 (text)")
                nums.nth(i).click()
                wait_for_network_idle(page)
                return True
        return False

    # 2) data-pagenumber 기반 페이지 버튼 찾기
    def try_click_data_number() -> bool:
        selector = f".common_paginate [data-pagenumber='{page_num}']"
        btn = page.locator(selector)
        if btn.count() > 0:
            print(f"[리뷰] {page_num} 페이지로 이동 (data-pagenumber)")
            btn.first.click()
            wait_for_network_idle(page)
            return True
        return False

    # 3) 텍스트 페이지 번호 먼저 시도
    if try_click_text_number():
        return True

    # 4) data-pagenumber로 직접 시도
    if try_click_data_number():
        return True

    # 5) 그래도 없으면 nav_edge_next 클릭해서 페이지 그룹 이동
    next_btn = page.locator(
        ".common_paginate .nav_edge_next, "
        ".common_paginate .page_nav_area .nav_edge_next"
    )

    if next_btn.count() > 0:
        print(f"[리뷰] page_num={page_num} 보이지 않음 → 다음 그룹(>) 클릭")
        next_btn.first.click()
        wait_for_network_idle(page)

        # 다시 시도
        if try_click_text_number():
            return True
        if try_click_data_number():
            return True

    print(f"[리뷰] {page_num} 페이지 이동 실패")
    return False


# 리뷰 한 페이지 파싱
def parse_reviews_on_page(page: Page) -> List[Dict]:
    """
    현재 리뷰 페이지에서 리뷰 항목들을 파싱.
    """
    results: List[Dict] = []

    items = page.locator(
        "#danawa-prodBlog-companyReview-content-list ul.rvw_list > li.danawa-prodBlog-companyReview-clazz-more"
    )
    count = items.count()
    print(f"[리뷰] 이 페이지에서 리뷰 {count}개 발견")

    for i in range(count):
        li = items.nth(i)

        # 별점: "100점", "80점" 형태
        rating = None
        star_mask = li.locator(".top_info .point_type_s .star_mask")
        if star_mask.count() > 0:
            rating_text = star_mask.first.inner_text().strip()
            rating = rating_text.replace("점", "") if rating_text else None

        # 쇼핑몰명
        mall = None
        mall_span = li.locator(".top_info .mall span").nth(0)
        if mall_span.count() > 0:
            mall = mall_span.inner_text().strip()

        # 날짜
        date = None
        date_el = li.locator(".top_info .date")
        if date_el.count() > 0:
            date = date_el.first.inner_text().strip()

        # 작성자 ID
        user = None
        user_el = li.locator(".top_info .name")
        if user_el.count() > 0:
            user = user_el.first.inner_text().strip()

        # 제목
        title = None
        title_el = li.locator(".rvw_atc .tit_W p.tit")
        if title_el.count() > 0:
            title = title_el.first.inner_text().strip()

        # 내용
        content = None
        content_el = li.locator(".rvw_atc .atc")
        if content_el.count() > 0:
            content = content_el.first.inner_text().strip()

        results.append(
            {
                "rating": rating,
                "mall": mall,
                "date": date,
                "user": user,
                "title": title,
                "content": content,
            }
        )

    return results


# 단일 상품(특정 pcode)의 리뷰 전체 크롤링
def crawl_reviews_for_product(
    page: Page,
    product_url: str,
    main_pcode: str,
    option_pcode: str,
) -> List[Dict]:
    """
    하나의 상품(또는 그 '다른 구성' 옵션)의 리뷰를 전 페이지에서 수집.
    - product_url 뒤에 #bookmark_cm_opinion를 붙여 리뷰 탭으로 바로 이동.
    """
    review_url = product_url
    if "#bookmark_cm_opinion" not in review_url:
        # 리스트에서 이미 bookmark_cm_opinion 포함된 링크를 가져온 경우가 아니라면 직접 붙여줌
        if "#" in review_url:
            # 기존 해시가 있으면 제거
            review_url = review_url.split("#", 1)[0]
        review_url = review_url + "#bookmark_cm_opinion"

    print(f"[리뷰] URL 진입: {review_url}")
    page.goto(review_url)
    wait_for_network_idle(page)

    results: List[Dict] = []

    current_page = 1
    fail_count = 0
    FAIL_LIMIT = 5   # 5번 연속 이동 실패 시 무한 루프로 판단하고 종료

    while True:
        # 1) 페이지 이동
        if current_page > 1:
            ok = go_review_page(page, current_page)
            if not ok:
                fail_count += 1
                print(f"[리뷰] 페이지 이동 실패 누적: {fail_count}")

                if fail_count >= FAIL_LIMIT:
                    print("[리뷰] 연속 실패 → 무한 루프로 판단하고 종료")
                    break
            else:
                fail_count = 0  # 정상 이동 시 fail 카운터 초기화

        # 2) 리뷰 수집
        page_results = parse_reviews_on_page(page)
        for r in page_results:
            r["main_pcode"] = main_pcode
            r["option_pcode"] = option_pcode
            r["main_url"] = product_url
            r["option_url"] = product_url
        results.extend(page_results)

        # 3) 다음 페이지 존재 여부 확인
        next_page_num = current_page + 1

        # 다음 번호 버튼(data-pagenumber 또는 텍스트 기반)이 있는지 확인
        next_number_exists = page.locator(
            f".common_paginate .page_nav_area .page_num[data-pagenumber='{next_page_num}'], "
            f".common_paginate [data-pagenumber='{next_page_num}']"
        ).count() > 0

        # nav_edge_next에 data-pagenumber가 있는 경우 = 다음 그룹 존재
        next_edge = page.locator(".common_paginate .nav_edge_next")
        has_next_edge = False
        if next_edge.count() > 0:
            data_attr = next_edge.first.get_attribute("data-pagenumber")
            if data_attr and data_attr.isdigit() and int(data_attr) >= next_page_num:
                has_next_edge = True

        next_group_exists = has_next_edge

        # 4) 페이지 번호도 없고, > 버튼도 없다 = 마지막 페이지
        if not next_number_exists and not next_group_exists:
            print("[리뷰] 더 이상의 페이지가 없음 → 리뷰 종료")
            break

        current_page += 1   # 다음 페이지로 이동

    print(f"[리뷰] pcode={option_pcode} 리뷰 총 {len(results)}개 수집")
    return results


# 특정 상품 + '다른 구성' 옵션까지 풀 스캔
def crawl_single_product_with_variants(page: Page, product_url: str) -> List[Dict]:
    """
    하나의 대표 상품 URL에 대해:
    1) 대표 상품(pcode) 리뷰 전부 수집
    2) '다른 구성' 옵션이 있으면 각 옵션 URL로 가서 리뷰 전부 수집
    """
    all_reviews: List[Dict] = []

    main_pcode = extract_pcode_from_url(product_url)
    print(f"\n[상품] 대표 상품 진입: {product_url} (pcode={main_pcode})")

    # 1) 대표 상품 리뷰
    reviews_main = crawl_reviews_for_product(
        page=page,
        product_url=product_url,
        main_pcode=main_pcode,
        option_pcode=main_pcode,
    )
    all_reviews.extend(reviews_main)

    # 2) '다른 구성' 옵션 파싱
    page.goto(product_url)
    wait_for_network_idle(page)
    variants = get_variant_links(page)

    for v in variants:
        # is-active = 기본 옵션 (이미 대표 상품으로 크롤링했을 가능성이 높음)
        if v.get("is_default"):
            print(f"[옵션] 기본 옵션(이미 수집 가정) skip: {v.get('spec')} ({v.get('pcode')})")
            continue

        opt_url = v.get("url")
        opt_pcode = v.get("pcode")
        print(f"[옵션] 다른 구성 진입: {opt_url} (pcode={opt_pcode}, spec={v.get('spec')})")

        reviews_opt = crawl_reviews_for_product(
            page=page,
            product_url=opt_url,
            main_pcode=main_pcode,
            option_pcode=opt_pcode,
        )
        all_reviews.extend(reviews_opt)

    return all_reviews


# 전체 카테고리 크롤링
def crawl_category(
    category_url: str,
    output_csv: str,
    max_pages: int,
    max_items_per_page: Optional[int],
    headless: bool,
    max_total_items: Optional[int],
    base_delay_ms: int,
    long_format: bool,
) -> None:
    """
    카테고리 URL을 받아:
    - 페이지네이션을 돌며
    - 각 페이지의 상품 리스트를 순회하고
    - 각 상품 상세 → '다른 구성' 옵션까지 모두 리뷰를 수집
    - CSV로 저장
    """
    playwright: Playwright = sync_playwright().start()
    browser = playwright.chromium.launch(headless=headless)
    context: BrowserContext = browser.new_context(
        viewport={"width": 1366, "height": 800},
        user_agent=(
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
        locale="ko-KR",
    )
    page: Page = context.new_page()

    print(f"[시작] 카테고리 URL: {category_url}")
    page.goto(category_url)
    wait_for_network_idle(page)

    all_reviews: List[Dict] = []
    total_products_visited = 0

    for page_num in range(1, max_pages + 1):
        if page_num > 1:
            ok = go_category_page(page, page_num)
            if not ok:
                print(f"[카테고리] {page_num} 페이지 이동 실패 → 크롤링 종료")
                break

        # 현재 페이지에서 상품 리스트 수집
        product_urls = parse_product_list(page, max_items_per_page=max_items_per_page)
        if not product_urls:
            print("[리스트] 상품 URL을 찾지 못함 → 이 페이지는 스킵")
            continue

        for product_url in product_urls:
            if max_total_items is not None and total_products_visited >= max_total_items:
                print("[제한] max_total_items 초과 → 크롤링 종료")
                break

            total_products_visited += 1
            print("\n==============================")
            print(f"[상품 #{total_products_visited}] {product_url}")
            print("==============================")

            try:
                product_reviews = crawl_single_product_with_variants(page, product_url)
                all_reviews.extend(product_reviews)
            except Exception as e:
                print(f"[에러] 상품 처리 중 예외 발생: {e}")

            # 사람같은 지연
            time.sleep(base_delay_ms / 1000.0)

        if max_total_items is not None and total_products_visited >= max_total_items:
            break

    # CSV 저장
    fieldnames = [
        "main_pcode",
        "option_pcode",
        "main_url",
        "option_url",
        "rating",
        "title",
        "content",
        "mall",
        "date",
        "user",
    ]

    print(f"\n[저장] 총 리뷰 {len(all_reviews)}개 → {output_csv}")
    with open(output_csv, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in all_reviews:
            writer.writerow(row)

    browser.close()
    playwright.stop()
    print("[완료] 크롤링 종료")


# argparse + main
def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Danawa category crawler -> CSV")
    parser.add_argument("--category-url", required=True, help="Danawa category URL (list view)")
    parser.add_argument("--output", default="danawa_output.csv", help="Output CSV filepath")
    parser.add_argument("--pages", type=int, default=1, help="Max pages to crawl")
    parser.add_argument(
        "--items-per-page",
        type=int,
        default=0,
        help="Max items per page (0 for all)",
    )
    parser.add_argument("--headless", action="store_true", help="Run browser headless")
    parser.add_argument(
        "--max-total-items",
        type=int,
        default=0,
        help="Stop after N items across pages (0=unlimited)",
    )
    parser.add_argument(
        "--delay-ms",
        type=int,
        default=1000,
        help="Base human-like delay in ms (기본값: 1000ms)",
    )
    parser.add_argument(
        "--long-format",
        action="store_true",
        help="Export as rows: 상품명,URL,key,value (현재는 미사용)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    crawl_category(
        category_url=args.category_url,
        output_csv=args.output,
        max_pages=args.pages,
        max_items_per_page=(args.items_per_page or None),
        headless=args.headless,
        max_total_items=(args.max_total_items or None),
        base_delay_ms=args.delay_ms,
        long_format=args.long_format,
    )


if __name__ == "__main__":
    main()
