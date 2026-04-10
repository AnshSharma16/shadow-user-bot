"""
Shadow User Bot v3 — Behavioral Analysis System for Cuemath.
Upgrades over v2:
  - Real hesitation detection (element wait time, not random delay)
  - Learning/value signal detection per step
  - Time-to-first-value tracking
  - Smarter CTA counting (visible + relevant only)
  - Behavioral diagnosis layer in report
  - Mandatory drop-off probability with fixed scoring model
"""

import time
import json
import random
import os
from datetime import datetime
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout
from analyzer import analyze_steps, generate_report


def human_delay(min_ms=800, max_ms=2500):
    delay = random.uniform(min_ms, max_ms) / 1000
    time.sleep(delay)
    return delay


def safe_click(page, selectors, label="element"):
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if el.is_visible(timeout=3000):
                el.scroll_into_view_if_needed()
                try:
                    text = el.inner_text().lower()
                except:
                    text = ""

                if not any(k in text for k in ["trial", "start", "get started"]):
                    continue

                el.click()
                print(f"  ✓ Clicked [{label}] via: {sel}")
                return True
        except Exception:
            continue
    print(f"  ✗ Could not click [{label}]")
    return False


def count_inputs_all(page):
    """Count inputs on main page + iframes + modals."""
    count = 0
    try:
        count += page.locator("input:visible, select:visible, textarea:visible").count()
    except Exception:
        pass
    for frame in page.frames[1:]:
        try:
            count += frame.locator("input:visible, select:visible, textarea:visible").count()
        except Exception:
            pass
    try:
        count += page.locator(
            "[role='dialog'] input, [class*='modal'] input, "
            "[class*='popup'] input, [class*='overlay'] input"
        ).count()
    except Exception:
        pass
    return count


def count_ctas(page):
    """Count only visible, action-oriented CTAs. Avoids nav/footer noise."""
    try:
        # High-signal CTA phrases — specific to ed-tech trial flows
        high_signal = ["Book a Free Trial", "Book Free Trial", "Get Free Trial",
                       "Start Free Trial", "Enroll Now", "Join Now", "Get Started"]
        count = 0
        for phrase in high_signal:
            els = page.locator(f"button:has-text('{phrase}'), a:has-text('{phrase}')")
            for i in range(els.count()):
                try:
                    if els.nth(i).is_visible(timeout=500):
                        count += 1
                except Exception:
                    pass
        # Fallback: any visible button/link with "trial" or "book" in href/text
        if count == 0:
            for sel in ["a[href*='book']:visible", "a[href*='trial']:visible",
                        "button:has-text('Book'):visible", "button:has-text('Trial'):visible"]:
                try:
                    count += page.locator(sel).count()
                except Exception:
                    pass
        return min(count, 6)
    except Exception:
        return 0


def detect_real_hesitation(page, target_selectors: list, timeout_ms=8000) -> float:
    """
    Measure real interaction hesitation: time until a key interactive element
    becomes visible and stable. Returns seconds waited.
    This replaces random delay with a genuine signal — if the element takes
    longer to appear, that maps to real user wait time / confusion.
    """
    t0 = time.time()
    for sel in target_selectors:
        try:
            page.wait_for_selector(sel, state="visible", timeout=timeout_ms)
            elapsed = round(time.time() - t0, 2)
            return elapsed
        except Exception:
            continue
    # Element never appeared — maximum hesitation signal
    return round(time.time() - t0, 2)


def detect_learning_signal(page) -> dict:
    """
    Detect whether the page delivers learning value.
    Scans visible text for educational keywords. Returns signal dict.
    """
    LEARNING_KEYWORDS = [
        "lesson", "class", "example", "problem", "video",
        "worksheet", "concept", "exercise", "curriculum",
        "grade", "math", "algebra", "geometry", "learn",
    ]
    try:
        text = page.evaluate("() => document.body.innerText.toLowerCase()")
        found = [kw for kw in LEARNING_KEYWORDS if kw in text]
        value_detected = len(found) >= 2  # at least 2 signals = meaningful content
        return {
            "value_detected": value_detected,
            "matched_keywords": found[:5],  # cap for brevity
            "keyword_count": len(found),
        }
    except Exception:
        return {"value_detected": False, "matched_keywords": [], "keyword_count": 0}


def detect_modal_open(page):
    try:
        for sel in [
            "[role='dialog']:visible",
            "[class*='modal']:visible",
            "[class*='popup']:visible",
            "[class*='overlay']:visible",
            "[class*='drawer']:visible",
            "[class*='bottomsheet']:visible",
        ]:
            if page.locator(sel).count() > 0:
                return True
    except Exception:
        pass
    return False


def get_perf_metrics(page):
    try:
        return page.evaluate("""() => {
            const nav = performance.getEntriesByType('navigation')[0] || {};
            const paint = {};
            performance.getEntriesByType('paint').forEach(e => { paint[e.name] = e.startTime; });
            const lcp_entries = performance.getEntriesByType('largest-contentful-paint');
            const lcp = lcp_entries.length ? lcp_entries[lcp_entries.length-1].startTime : null;
            return {
                fcp: paint['first-contentful-paint'] ? Math.round(paint['first-contentful-paint']) : null,
                lcp: lcp ? Math.round(lcp) : null,
                dom_nodes: document.querySelectorAll('*').length,
                dom_interactive_ms: nav.domInteractive ? Math.round(nav.domInteractive) : null,
                transfer_size_kb: nav.transferSize ? Math.round(nav.transferSize / 1024) : null,
            };
        }""")
    except Exception:
        return {}


def get_scroll_depth(page):
    try:
        return page.evaluate("""() => {
            const h = document.documentElement.scrollHeight;
            const vh = window.innerHeight;
            return {
                page_height: h,
                viewport_height: vh,
                above_fold_pct: Math.round((vh / h) * 100)
            };
        }""")
    except Exception:
        return {}


def take_screenshot(page, step_num, label, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    fname = os.path.join(out_dir, f"step{step_num}_{label}.png")
    try:
        page.screenshot(path=fname, full_page=False)
        print(f"  📸 Screenshot → {fname}")
        return fname
    except Exception:
        return None


def get_page_title(page):
    try:
        return page.title()[:80]
    except Exception:
        return "Unknown"


def run_bot():
    steps = []
    run_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    screenshot_dir = f"screenshots_{run_id}"
    time_to_first_value = "NOT ACHIEVED"

    print("\n" + "═"*62)
    print("  🤖  SHADOW USER BOT v3 — Behavioral Analysis System")
    print("  🎯  Target: https://www.cuemath.com/")
    print("═"*62 + "\n")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, slow_mo=600)
        context = browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/122.0.0.0 Safari/537.36"
            )
        )
        page = context.new_page()
        session_start = time.time()

        # ── STEP 1: Landing Page ──────────────────────────────────────
        print("► Step 1: Landing Page")
        t0 = time.time()
        try:
            page.goto("https://www.cuemath.com/", timeout=30000, wait_until="domcontentloaded")
            page.wait_for_load_state("networkidle", timeout=15000)
        except PlaywrightTimeout:
            pass

        load_time = round(time.time() - t0, 2)
        perf = get_perf_metrics(page)
        scroll_info = get_scroll_depth(page)

        # Real hesitation: how long until the primary CTA becomes interactive
        hesitation = detect_real_hesitation(page, [
            "text=Book a Free Trial", "a:has-text('Free Trial')",
            "button:has-text('Book')", "[href*='book' i]",
        ], timeout_ms=6000)
        print(f"  ⏱  Real hesitation (CTA readiness): {hesitation}s")

        inputs = count_inputs_all(page)
        ctas = count_ctas(page)
        value_signal = detect_learning_signal(page)
        shot = take_screenshot(page, 1, "landing", screenshot_dir)

        if value_signal["value_detected"] and time_to_first_value == "NOT ACHIEVED":
            time_to_first_value = f"ACHIEVED at Step 1 ({round(time.time()-session_start, 1)}s)"

        steps.append({
            "step": 1,
            "name": "Landing Page",
            "url": page.url,
            "title": get_page_title(page),
            "load_time": load_time,
            "time_spent": hesitation,
            "input_fields": inputs,
            "cta_count": ctas,
            "perf": perf,
            "scroll_info": scroll_info,
            "screenshot": shot,
            "modal_open": detect_modal_open(page),
            "value_signal": value_signal,
        })
        print(f"  Load: {load_time}s | FCP: {perf.get('fcp','?')}ms | "
              f"LCP: {perf.get('lcp','?')}ms | CTAs: {ctas} | "
              f"Value detected: {value_signal['value_detected']}")

        # ── STEP 2: CTA Click ─────────────────────────────────────────
        print("\n► Step 2: Clicking 'Book a Free Trial'")
        t0 = time.time()
        url_before_click = page.url

        cta_selectors = [
            "text=Get Started",
    "button:has-text('Get Started')",
    "a:has-text('Get Started')",
        ]

        clicked = safe_click(page, cta_selectors, "Book a Free Trial")
        time.sleep(1.5)

        url_after_click = page.url
        url_changed = url_before_click != url_after_click
        modal_appeared = detect_modal_open(page)

        # ── CTA failure detection (CRITICAL) ─────────────────────────
        cta_no_response = clicked and not url_changed and not modal_appeared

        if url_changed:
            print(f"  → New page: {url_after_click[:60]}")
            try:
                page.wait_for_load_state("domcontentloaded", timeout=8000)
            except PlaywrightTimeout:
                pass
        elif modal_appeared:
            print(f"  → Modal opened (URL unchanged — no page nav)")
            time.sleep(0.8)
        else:
            if cta_no_response:
                print(f"  ⚠ CRITICAL: CTA click produced NO visible system response")
            else:
                print(f"  → No navigation or modal detected")

        # Real hesitation: wait for first form input to appear
        hesitation = detect_real_hesitation(page, [
            "input[type='text']", "input[type='tel']",
            "input[type='email']", "input[type='number']",
            "[role='dialog'] input", "[class*='modal'] input",
        ], timeout_ms=5000)
        print(f"  ⏱  Real hesitation (form readiness): {hesitation}s")

        inputs = count_inputs_all(page)
        value_signal2 = detect_learning_signal(page)
        step_time = round(time.time() - t0, 2)
        shot2 = take_screenshot(page, 2, "cta_click", screenshot_dir)

        if value_signal2["value_detected"] and time_to_first_value == "NOT ACHIEVED":
            time_to_first_value = f"ACHIEVED at Step 2 ({round(time.time()-session_start, 1)}s)"

        steps.append({
            "step": 2,
            "name": "CTA Click / Trial Booking",
            "url": page.url,
            "title": get_page_title(page),
            "load_time": round(max(step_time - hesitation, 0), 2),
            "time_spent": round(hesitation, 2),
            "input_fields": inputs,
            "cta_count": count_ctas(page),
            "cta_clicked": clicked,
            "url_changed": url_changed,
            "modal_opened": modal_appeared,
            "cta_no_response": cta_no_response,
            "screenshot": shot2,
            "modal_open": modal_appeared,
            "value_signal": value_signal2,
        })
        print(f"  Inputs (incl. modal/iframe): {inputs} | Modal: {modal_appeared} | "
              f"URL changed: {url_changed} | Value: {value_signal2['value_detected']}")

        # ── STEP 3: Form Interaction ──────────────────────────────────
        print("\n► Step 3: Form Exploration")
        t0 = time.time()

        for pos in [200, 400, 600, 800, 600, 400, 200]:
            page.evaluate(f"window.scrollTo(0, {pos})")
            time.sleep(random.uniform(0.2, 0.5))

        filled = False
        fill_target = None

        try:
            inp = page.locator(
                "input[type='text'], input[type='tel'], input[type='number'], input[type='email']"
            ).first
            if inp.is_visible(timeout=2000):
                inp.click()
                time.sleep(0.3)
                inp.type("Test User", delay=70)
                filled = True
                fill_target = "main page"
        except Exception:
            pass

        if not filled:
            for frame in page.frames[1:]:
                try:
                    inp = frame.locator(
                        "input[type='text'], input[type='tel'], input[type='number'], input[type='email']"
                    ).first
                    if inp.is_visible(timeout=1500):
                        inp.click()
                        time.sleep(0.3)
                        inp.type("Test User", delay=70)
                        filled = True
                        fill_target = "iframe"
                        break
                except Exception:
                    continue

        if filled:
            print(f"  ✓ Filled input on {fill_target}")
        else:
            print(f"  ✗ No fillable inputs (JS-gated or OTP required)")

        # Real hesitation: wait for submit/next button to become clickable
        hesitation = detect_real_hesitation(page, [
            "button[type='submit']", "button:has-text('Next')",
            "button:has-text('Continue')", "button:has-text('Submit')",
            "input[type='submit']",
        ], timeout_ms=4000)
        print(f"  ⏱  Real hesitation (submit readiness): {hesitation}s")

        inputs = count_inputs_all(page)
        scroll_info3 = get_scroll_depth(page)
        value_signal3 = detect_learning_signal(page)
        shot3 = take_screenshot(page, 3, "form_explore", screenshot_dir)

        if value_signal3["value_detected"] and time_to_first_value == "NOT ACHIEVED":
            time_to_first_value = f"ACHIEVED at Step 3 ({round(time.time()-session_start, 1)}s)"

        steps.append({
            "step": 3,
            "name": "Form Exploration",
            "url": page.url,
            "title": get_page_title(page),
            "load_time": 0,
            "time_spent": round(hesitation, 2),
            "input_fields": inputs,
            "cta_count": count_ctas(page),
            "form_filled_partially": filled,
            "fill_target": fill_target,
            "scroll_info": scroll_info3,
            "screenshot": shot3,
            "modal_open": detect_modal_open(page),
            "value_signal": value_signal3,
        })
        print(f"  Inputs: {inputs} | Above fold: {scroll_info3.get('above_fold_pct','?')}% | "
              f"Value: {value_signal3['value_detected']}")

        # ── STEP 4: Exit Intent ───────────────────────────────────────
        print("\n► Step 4: Exit Intent / Abandonment")
        t0 = time.time()

        try:
            page.mouse.move(640, 800)
            time.sleep(0.2)
            page.mouse.move(640, 400)
            time.sleep(0.2)
            page.mouse.move(640, 50)
            time.sleep(0.4)
            page.mouse.move(640, 400)
        except Exception:
            pass

        try:
            page.go_back(timeout=8000)
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            try:
                page.goto("https://www.cuemath.com/", timeout=15000, wait_until="domcontentloaded")
            except Exception:
                pass

        hesitation = detect_real_hesitation(page, [
            "text=Book a Free Trial", "a:has-text('Free Trial')",
        ], timeout_ms=4000)
        shot4 = take_screenshot(page, 4, "exit_intent", screenshot_dir)

        steps.append({
            "step": 4,
            "name": "Exit Intent / Back Navigation",
            "url": page.url,
            "title": get_page_title(page),
            "load_time": 0,
            "time_spent": round(hesitation, 2),
            "input_fields": count_inputs_all(page),
            "cta_count": count_ctas(page),
            "exit_intent": True,
            "screenshot": shot4,
            "modal_open": False,
            "value_signal": {"value_detected": False, "matched_keywords": [], "keyword_count": 0},
        })
        print(f"  Exit intent triggered | Re-engagement hesitation: {round(hesitation,2)}s")

        browser.close()

    print("\n" + "═"*62)
    print("  📊  Running behavioral analysis...")
    print("═"*62)

    analysis = analyze_steps(steps)
    analysis["time_to_first_value"] = time_to_first_value
    report_text, report_json = generate_report(steps, analysis)

    print(report_text)

    out_file = f"shadow_report_{run_id}.json"
    with open(out_file, "w") as f:
        json.dump(report_json, f, indent=2)

    print(f"\n  💾  JSON  → {out_file}")
    print(f"  📸  Screenshots → {screenshot_dir}/\n")


if __name__ == "__main__":
    run_bot()