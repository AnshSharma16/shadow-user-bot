"""
analyzer.py v3 — Behavioral Analysis Engine for Shadow User Bot.
Upgrades over v2:
  - Fixed drop-off scoring model (inputs>4: +25, hesitation>3s: +20,
    multi-step: +15, no value: +30) — capped at 100
  - Value detection integrated into scoring
  - Product-level observation language (not generic UX copy)
  - Behavioral Diagnosis section in report
  - Time-to-first-value surfaced in summary
"""

from datetime import datetime


# ── Thresholds ────────────────────────────────────────────────────────────────
HESITATION_THRESHOLD_S   = 3.0    # interaction hesitation → confusion signal
HIGH_FRICTION_FIELDS     = 4      # form inputs > this = high cognitive load
SLOW_LOAD_THRESHOLD_S    = 3.5    # wall-clock load threshold
LCP_GOOD_MS              = 2500   # Core Web Vitals: good LCP
LCP_POOR_MS              = 4000   # Core Web Vitals: poor LCP
FCP_GOOD_MS              = 1800   # FCP threshold
DOM_BLOAT_THRESHOLD      = 1500   # DOM nodes above this = architectural debt
ABOVE_FOLD_LOW_PCT       = 20     # CTA buried if only this % is above fold

# ── Fixed drop-off scoring weights (per spec) ─────────────────────────────────
SCORE_HIGH_FORM_FRICTION = 25     # inputs > 4
SCORE_HESITATION         = 20     # hesitation > 3s
SCORE_MULTI_STEP         = 15     # flow requires 3+ steps
SCORE_NO_VALUE           = 30     # no learning signal detected


def classify_step(step: dict) -> dict:
    observations = []
    risks = []
    recommendations = []
    score_penalty = 0

    time_spent   = step.get("time_spent", 0)
    inputs       = step.get("input_fields", 0)
    load_time    = step.get("load_time", 0)
    ctas         = step.get("cta_count", 0)
    exit_intent  = step.get("exit_intent", False)
    filled       = step.get("form_filled_partially", False)
    cta_clicked  = step.get("cta_clicked", None)
    modal_opened = step.get("modal_opened", False)
    url_changed  = step.get("url_changed", None)
    perf         = step.get("perf", {}) or {}
    scroll_info  = step.get("scroll_info", {}) or {}
    value_signal = step.get("value_signal", {}) or {}
    step_num     = step.get("step", 0)

    lcp            = perf.get("lcp")
    fcp            = perf.get("fcp")
    dom_nodes      = perf.get("dom_nodes")
    transfer_kb    = perf.get("transfer_size_kb")
    above_fold_pct = scroll_info.get("above_fold_pct")
    value_detected = value_signal.get("value_detected", False)
    kw_count       = value_signal.get("keyword_count", 0)

    cta_no_response = step.get("cta_no_response", False)

    # ── Rule 0: CTA No System Response (CRITICAL — evaluated first) ───
    if cta_no_response:
        observations.append(
            "CTA click did not trigger any visible system response — no modal, no navigation, no form"
        )
        risks.append("No System Feedback")
        recommendations.append(
            "Ensure CTA produces immediate visible feedback (modal, navigation, or inline form)"
        )
        score_penalty += 40

    # ── Rule 1: Early Commitment ──────────────────────────────────────
    if step_num == 2 and url_changed and inputs == 0:
        observations.append(
            "User is taken directly into onboarding without experiencing clear value"
        )
        risks.append("Premature Commitment")
        recommendations.append(
            "Delay data collection. Show demo, sample lesson, or value proposition "
            "before asking for user input."
        )
        score_penalty += 35

    # ── Rule 2: Interaction Hesitation ────────────────────────────────
    if time_spent > HESITATION_THRESHOLD_S:
        observations.append(
            f"Interaction hesitation detected — {time_spent:.1f}s wait before "
            f"key element became interactive (threshold: {HESITATION_THRESHOLD_S}s)"
        )
        risks.append("Interaction Hesitation")
        score_penalty += SCORE_HESITATION
        if step_num == 1:
            recommendations.append(
                "Primary CTA took too long to become interactive. Ensure hero section "
                "renders with server-side HTML, not JS-injected content."
            )
        elif step_num == 2:
            recommendations.append(
                "Post-CTA form took too long to appear. If using a modal, preload its "
                "content in the background so it opens instantly on click."
            )
        elif step_num == 3:
            recommendations.append(
                "Submit action was not immediately available. Use progressive disclosure — "
                "show the next step only after the current field is complete."
            )

    # ── Rule 3: Learning / Value Signal ───────────────────────────────
    if not value_detected:
        observations.append(
            f"Delayed value delivery — no learning content detected on this step "
            f"(matched {kw_count} of required 2+ educational keywords)"
        )
        risks.append("No Value Signal")
        score_penalty += SCORE_NO_VALUE
        if step_num <= 2:
            recommendations.append(
                "Surface proof of learning value before asking for commitment. "
                "Add a sample problem, curriculum snippet, or video above the booking form."
            )
    else:
        kws = value_signal.get("matched_keywords", [])
        observations.append(
            f"Learning value signal detected — keywords: {', '.join(kws[:3])}"
        )

    # ── Rule 4: LCP ───────────────────────────────────────────────────
    if lcp is not None:
        if lcp > LCP_POOR_MS:
            observations.append(
                f"Performance friction (LCP/FCP delay) — LCP at {lcp}ms is POOR "
                f"(Core Web Vitals threshold: <2500ms)"
            )
            risks.append("Core Web Vitals Failure")
            score_penalty += 20
            recommendations.append(
                f"LCP of {lcp}ms will suppress paid ad Quality Scores and raise bounce rate. "
                "Preload hero image, defer third-party scripts, use CDN."
            )
        elif lcp > LCP_GOOD_MS:
            observations.append(f"Performance friction (LCP/FCP delay) — LCP {lcp}ms needs improvement")
            risks.append("Performance Warning")
            score_penalty += 10
            recommendations.append(f"LCP {lcp}ms: compress hero assets and reduce server TTFB.")
        else:
            observations.append(f"LCP {lcp}ms — within Core Web Vitals good range")

    # ── Rule 5: FCP ───────────────────────────────────────────────────
    if fcp is not None:
        if fcp > FCP_GOOD_MS:
            observations.append(
                f"Performance friction (LCP/FCP delay) — FCP {fcp}ms: "
                "users see a blank screen longer than acceptable"
            )
            risks.append("Render Blocking")
            score_penalty += 10
            recommendations.append(
                "Inline critical CSS, defer non-essential JS, preconnect to font/image CDN origins."
            )
        else:
            observations.append(f"FCP {fcp}ms — acceptable initial render")

    # ── Rule 6: Wall-clock load ───────────────────────────────────────
    if load_time > SLOW_LOAD_THRESHOLD_S:
        observations.append(
            f"Performance friction (LCP/FCP delay) — wall-clock load {load_time}s "
            f"exceeds {SLOW_LOAD_THRESHOLD_S}s threshold"
        )
        if "Performance Warning" not in risks and "Core Web Vitals Failure" not in risks:
            risks.append("Performance Friction")
        score_penalty += 15
        recommendations.append(
            f"Page took {load_time}s. Run Lighthouse; prioritise render-blocking resources."
        )
    elif load_time > 0:
        observations.append(f"Page load {load_time}s — acceptable")

    # ── Rule 7: DOM Bloat ─────────────────────────────────────────────
    if dom_nodes and dom_nodes > DOM_BLOAT_THRESHOLD:
        observations.append(
            f"High cognitive load due to form complexity — DOM has {dom_nodes} nodes "
            f"(target <{DOM_BLOAT_THRESHOLD}): third-party script accumulation"
        )
        risks.append("DOM Complexity")
        score_penalty += 8
        recommendations.append(
            f"{dom_nodes} DOM nodes: audit and remove non-essential third-party widgets."
        )
    elif dom_nodes:
        observations.append(f"DOM {dom_nodes} nodes — reasonable")

    # ── Rule 8: Transfer size ─────────────────────────────────────────
    if transfer_kb and transfer_kb > 3000:
        observations.append(f"Page weight {transfer_kb}KB — heavy for mobile users on slower connections")
        risks.append("Page Weight")
        score_penalty += 8
        recommendations.append(f"Compress images (WebP/AVIF), enable Brotli, code-split JS bundles.")
    elif transfer_kb:
        observations.append(f"Page weight {transfer_kb}KB")

    # ── Rule 9: High form friction ────────────────────────────────────
    if inputs > HIGH_FRICTION_FIELDS:
        observations.append(
            f"High cognitive load due to form complexity — {inputs} fields visible "
            f"(threshold: >{HIGH_FRICTION_FIELDS} = high friction for cold traffic)"
        )
        risks.append("High Form Friction")
        score_penalty += SCORE_HIGH_FORM_FRICTION
        recommendations.append(
            f"Reduce to 2 fields: name + phone. Collect the rest post-booking."
        )
    elif inputs > 0:
        observations.append(f"{inputs} form field(s) — moderate friction")
        score_penalty += 5

    # ── Rule 10: Modal vs page nav ─────────────────────────────────────
    if url_changed is False and modal_opened is True:
        observations.append(
            "CTA triggered a modal overlay — URL unchanged. "
            "Modal-based flows underperform dedicated pages by 15–30%"
        )
        risks.append("Modal Conversion Risk")
        score_penalty += 12
        recommendations.append(
            "Route 'Get Started' to /book — dedicated pages are indexable, "
            "shareable, and higher-converting than modals."
        )
    elif url_changed is True:
        observations.append("CTA navigated to a new page — positive conversion signal")

    # ── Rule 11: No CTA on landing ────────────────────────────────────
    if ctas == 0 and step_num == 1:
        observations.append("No action-oriented CTAs detected on landing page")
        risks.append("No CTA Visible")
        score_penalty += 20
        recommendations.append("Place primary CTA above the fold on the landing page.")
    elif ctas > 0 and step_num == 1:
        observations.append(f"{ctas} relevant CTA(s) visible — value proposition accessible")

    # ── Rule 12: CTA not clickable ────────────────────────────────────
    if cta_clicked is False:
        observations.append(
            "Primary CTA could not be located — discoverability or DOM structure issue"
        )
        risks.append("CTA Discoverability Failure")
        score_penalty += 25
        recommendations.append("Add data-testid='book-trial-cta' to the primary CTA.")

    # ── Rule 13: Above-fold depth ─────────────────────────────────────
    if above_fold_pct is not None and above_fold_pct < ABOVE_FOLD_LOW_PCT:
        observations.append(
            f"Only {above_fold_pct}% of page is above the fold — "
            "primary value proposition buried below scroll"
        )
        risks.append("Value Buried Below Fold")
        score_penalty += 10
        recommendations.append(
            "Move headline, sub-copy, and CTA above the fold. "
            "Users who don't see the offer in the first screen leave without scrolling."
        )

    # ── Rule 14: Partial form abandon ────────────────────────────────
    if filled:
        observations.append(
            "User initiated form entry but did not complete — "
            "strong abandonment signal with confirmed intent"
        )
        risks.append("Form Abandonment")
        score_penalty += 10
        recommendations.append(
            "Persist form state in sessionStorage and show exit-intent prompt "
            "('Save my spot') to re-capture abandoning users."
        )

    # ── Rule 15: Exit intent ──────────────────────────────────────────
    if exit_intent:
        observations.append(
            "Exit intent behaviour detected — user navigated away mid-flow, "
            "indicating unresolved objection or friction point"
        )
        risks.append("Drop-off")
        score_penalty += 30
        recommendations.append(
            "Deploy exit-intent overlay with trust signal (e.g. '50,000+ students') "
            "and a softer CTA on the booking step."
        )

    if not observations:
        observations.append("No friction signals detected at this step")

    return {
        **step,
        "observations": observations,
        "risks": risks,
        "recommendations": recommendations,
        "score_penalty": score_penalty,
        "value_detected": value_detected,
    }

def analyze_steps(steps: list) -> dict:
    enriched = [classify_step(s) for s in steps]

    total_penalty  = sum(s["score_penalty"] for s in enriched)
    total_time     = sum(s.get("time_spent", 0) + s.get("load_time", 0) for s in enriched)
    max_inputs     = max((s.get("input_fields", 0) for s in enriched), default=0)
    all_risks      = [r for s in enriched for r in s["risks"]]
    all_recs       = [r for s in enriched for r in s.get("recommendations", [])]

    # Fixed scoring model: multi-step penalty applies once if flow has 3+ steps
    if len(steps) >= 3:
        total_penalty += SCORE_MULTI_STEP

    # Drop-off: base 0, capped at 100
    drop_off_prob  = min(total_penalty, 100)
    friction_score = min(total_penalty, 100)

    # biggest_issue priority
    if "Premature Commitment" in all_risks:
        biggest_issue = "User asked for input before experiencing value"
    elif "No System Feedback" in all_risks:
        biggest_issue = "No system feedback after CTA interaction"
    else:
        biggest_issue = max(set(all_risks), key=all_risks.count) if all_risks else "None"

    # Value tracking
    steps_with_value = [s for s in enriched if s.get("value_detected")]
    any_value = len(steps_with_value) > 0

    # Behavioral diagnosis
    diagnosis = _build_behavioral_diagnosis(enriched, all_risks, any_value)

    cta_failure = any("No System Feedback" in s.get("risks", []) for s in enriched)

    # Pull LCP/FCP from step 1
    lcp, fcp = None, None
    for s in enriched:
        p = s.get("perf") or {}
        if p.get("lcp"):
            lcp, fcp = p["lcp"], p.get("fcp")
            break

    return {
        "enriched_steps": enriched,
        "drop_off_probability": drop_off_prob,
        "friction_score": friction_score,
        "biggest_issue": biggest_issue,
        "all_risks": list(set(all_risks)),
        "all_recommendations": all_recs,
        "total_time_s": round(total_time, 2),
        "max_form_fields": max_inputs,
        "step_count": len(steps),
        "lcp_ms": lcp,
        "fcp_ms": fcp,
        "any_value_detected": any_value,
        "behavioral_diagnosis": diagnosis,
        "time_to_first_value": None,  # set externally by main.py
        "cta_failure": cta_failure,
    }


def _build_behavioral_diagnosis(enriched: list, all_risks: list, any_value: bool) -> list:
    """Generate product-level behavioral diagnosis statements from risk patterns."""
    diagnosis = []

    risk_set = set(all_risks)

    # ── Define early_commit_steps immediately after risk_set ──────────
    early_commit_steps = [
        s for s in enriched
        if "Premature Commitment" in s.get("risks", [])
    ]

    cta_failure = "No System Feedback" in risk_set
    hesitation_steps = [s for s in enriched if "Interaction Hesitation" in s.get("risks", [])]
    value_miss_steps  = [s for s in enriched if "No Value Signal" in s.get("risks", [])]
    perf_issues       = {"Core Web Vitals Failure", "Performance Warning", "Performance Friction",
                         "Render Blocking"} & risk_set

    # ── PRIMARY FAILURE: Early Commitment (always first if present) ───
    if early_commit_steps:
        diagnosis.append(
            "PRIMARY FAILURE: User is pushed into onboarding before experiencing product value. "
            "This creates early commitment pressure and increases drop-off risk."
        )

    # ── CTA failure only if no early commitment ───────────────────────
    if cta_failure and not early_commit_steps:
        diagnosis.append(
            "PRIMARY FAILURE: CTA click does not trigger visible system response. "
            "This breaks action-to-outcome expectation and creates user uncertainty, "
            "which is a strong predictor of drop-off."
        )

    # ── Performance only surfaced when no CTA failure ─────────────────
    if perf_issues and not cta_failure:
        diagnosis.append(
            "PERFORMANCE BOTTLENECK: Page load latency is the first point of failure. "
            "Users experience friction before any content or value is delivered."
        )

    if value_miss_steps and not any_value:
        diagnosis.append(
            "ZERO VALUE DELIVERY: The user completed the entire flow without encountering "
            "a single learning moment. Cuemath's core product (math education) is invisible "
            "in the conversion funnel — users are asked to commit before they see what they're buying."
        )
    elif value_miss_steps:
        step_names = [s["name"] for s in value_miss_steps]
        diagnosis.append(
            f"DELAYED VALUE DELIVERY: Learning content was absent at: {', '.join(step_names)}. "
            "Users encounter commitment pressure (form, CTA) before experiencing product value."
        )

    if hesitation_steps:
        avg_h = round(sum(s["time_spent"] for s in hesitation_steps) / len(hesitation_steps), 1)
        diagnosis.append(
            f"INTERACTION FRICTION: Average hesitation across {len(hesitation_steps)} step(s) "
            f"was {avg_h}s — indicating UI unreadiness or unclear next-action signals."
        )

    if "Modal Conversion Risk" in risk_set:
        diagnosis.append(
            "CONVERSION ARCHITECTURE: The booking flow uses a modal overlay rather than a "
            "dedicated page. This reduces shareability, SEO value, and conversion rate. "
            "It also prevents users from bookmarking or returning to the flow later."
        )

    if "Drop-off" in risk_set and "Form Abandonment" in risk_set:
        diagnosis.append(
            "ABANDONMENT PATTERN: User showed intent (started form) but did not complete, "
            "followed by exit behavior. This is a classic mid-funnel dropout — "
            "the product created enough interest to engage but not enough trust to convert."
        )
    elif "Drop-off" in risk_set:
        diagnosis.append(
            "EXIT PATTERN: User navigated away before completing the flow. "
            "Unresolved objection — likely trust, price, or value uncertainty."
        )

    if not diagnosis:
        diagnosis.append("No significant behavioral patterns detected across this session.")

    return diagnosis


def generate_report(steps: list, analysis: dict) -> tuple[str, dict]:
    lines = []
    W = 64

    def pad(text, width=W-4):
        return f"║  {str(text):<{width}}║"

    def divider():
        return "╠" + "═"*(W-2) + "╣"

    def header(title):
        return ["╔" + "═"*(W-2) + "╗", f"║  {title:<{W-4}}║", "╠" + "═"*(W-2) + "╣"]

    def footer():
        return "╚" + "═"*(W-2) + "╝"

    # ── Header ────────────────────────────────────────────────────────
    lines += header("SHADOW USER BOT v3 — BEHAVIORAL ANALYSIS SYSTEM")
    lines.append(pad(f"Target  : https://www.cuemath.com/"))
    lines.append(pad(f"Run at  : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"))
    lines.append(pad(f"Session : {analysis['step_count']} steps  |  {analysis['total_time_s']}s total"))
    lines.append(footer())

    # ── Step breakdown ────────────────────────────────────────────────
    for s in analysis["enriched_steps"]:
        lines.append("")
        name_pad = max(1, W - 13 - len(s["name"]))
        lines.append(f"  ┌─ Step {s['step']}: {s['name']} " + "─" * name_pad)
        lines.append(f"  │  URL             : {s['url'][:W-22]}")

        if s.get("load_time", 0) > 0:
            lines.append(f"  │  Load time       : {s['load_time']}s")

        lines.append(f"  │  Hesitation      : {s['time_spent']}s  "
                     f"{'⚠ above threshold' if s['time_spent'] > 3 else '✓ ok'}")
        lines.append(f"  │  Inputs          : {s.get('input_fields', 0)}")
        lines.append(f"  │  CTAs            : {s.get('cta_count', 0)}")
        lines.append(f"  │  Value detected  : {'YES ✓' if s.get('value_detected') else 'NO ✗'}")

        perf = s.get("perf") or {}
        if perf.get("lcp"):
            lcp_flag = "POOR" if perf["lcp"] > 4000 else ("FAIR" if perf["lcp"] > 2500 else "GOOD")
            lines.append(f"  │  LCP / FCP       : {perf['lcp']}ms [{lcp_flag}]  |  FCP: {perf.get('fcp','?')}ms")
        if perf.get("dom_nodes"):
            lines.append(f"  │  DOM nodes       : {perf['dom_nodes']}")

        if s.get("step") == 2:
            lines.append(f"  │  Modal opened    : {'YES' if s.get('modal_opened') else 'No'}")
            lines.append(f"  │  URL changed     : {'Yes' if s.get('url_changed') else 'No — same page'}")

        si = s.get("scroll_info") or {}
        if si.get("page_height"):
            lines.append(f"  │  Page height     : {si['page_height']}px  |  Above fold: {si.get('above_fold_pct','?')}%")

        if s.get("risks"):
            lines.append(f"  │  ⚠ Risks         : {', '.join(s['risks'])}")

        lines.append(f"  │  Observations:")
        for obs in s["observations"]:
            words, line_buf = obs.split(), ""
            for word in words:
                if len(line_buf) + len(word) + 1 > W - 12:
                    lines.append(f"  │    • {line_buf.rstrip()}")
                    line_buf = word + " "
                else:
                    line_buf += word + " "
            if line_buf.strip():
                lines.append(f"  │    • {line_buf.rstrip()}")

        if s.get("recommendations"):
            lines.append(f"  │  Recommendations:")
            for rec in s["recommendations"]:
                words, line_buf, first = rec.split(), "", True
                for word in words:
                    if len(line_buf) + len(word) + 1 > W - 12:
                        prefix = "  │    → " if first else "  │      "
                        lines.append(f"{prefix}{line_buf.rstrip()}")
                        line_buf = word + " "
                        first = False
                    else:
                        line_buf += word + " "
                if line_buf.strip():
                    prefix = "  │    → " if first else "  │      "
                    lines.append(f"{prefix}{line_buf.rstrip()}")

        lines.append(f"  └" + "─" * (W - 4))

    # ── Behavioral Diagnosis ─────────────────────────────────────────
    lines.append("")
    lines += header("BEHAVIORAL DIAGNOSIS")
    for i, d in enumerate(analysis.get("behavioral_diagnosis", []), 1):
        words, line_buf, first = d.split(), "", True
        for word in words:
            if len(line_buf) + len(word) + 1 > W - 8:
                prefix = f"  {i}. " if first else "     "
                lines.append(f"║ {prefix}{line_buf.rstrip():<{W-7}}║")
                line_buf = word + " "
                first = False
            else:
                line_buf += word + " "
        if line_buf.strip():
            prefix = f"  {i}. " if first else "     "
            lines.append(f"║ {prefix}{line_buf.rstrip():<{W-7}}║")
    lines.append(footer())

    # ── Critical Finding ──────────────────────────────────────────────
    if analysis.get("cta_failure"):
        lines.append("")
        lines += header("⚠ CRITICAL FINDING")
        lines.append(pad("CTA click does not trigger visible response"))
        lines.append(pad("→ user uncertainty → high drop-off risk"))
        lines.append(pad("Fix: CTA must produce immediate feedback (modal / page nav / inline form)"))
        lines.append(footer())

    # ── Final Summary ────────────────────────────────────────────────
    lines.append("")
    lines += header("FINAL SUMMARY")

    dp = analysis["drop_off_probability"]
    display_dp = min(dp, 85)
    if dp >= 70:
        dp_label = "HIGH"
    elif dp >= 40:
        dp_label = "MODERATE"
    else:
        dp_label = "LOW"
    dp_bar = "█" * (dp // 10) + "░" * (10 - dp // 10)
    lcp_ms = analysis.get("lcp_ms")
    lcp_label = ""
    if lcp_ms:
        lcp_label = f"{lcp_ms}ms ({'GOOD' if lcp_ms < 2500 else 'FAIR' if lcp_ms < 4000 else 'POOR'})"

    lines.append(pad(f"Drop-off Risk        : {dp_label}  [{dp_bar}]  ({display_dp}%)"))
    lines.append(pad(f"Friction Score       : {analysis['friction_score']}/100"))
    lines.append(pad(f"Biggest Issue        : {analysis['biggest_issue']}"))
    lines.append(pad(f"Time to First Value  : {analysis.get('time_to_first_value', 'NOT ACHIEVED')}"))
    lines.append(pad(f"Value Detected       : {'YES — learning signal present' if analysis.get('any_value_detected') else 'NO — user never saw product value'}"))
    if lcp_label:
        lines.append(pad(f"LCP (Core Web Vital) : {lcp_label}"))
    if analysis.get("fcp_ms"):
        lines.append(pad(f"FCP                  : {analysis['fcp_ms']}ms"))
    lines.append(pad(f"Max Form Fields      : {analysis['max_form_fields']}"))
    lines.append(pad(f"Total Steps          : {analysis['step_count']}"))
    lines.append(pad(f"Total Session Time   : {analysis['total_time_s']}s"))

    all_r = ", ".join(analysis["all_risks"]) if analysis["all_risks"] else "None"
    if len(all_r) > W - 26:
        all_r = all_r[:W-29] + "..."
    lines.append(pad(f"Risk Categories      : {all_r}"))

    lines.append(divider())
    if dp >= 70:
        verdict = "🔴  HIGH DROP-OFF RISK — Immediate product intervention required"
    elif dp >= 40:
        verdict = "🟡  MODERATE RISK — Optimize value delivery and form flow"
    else:
        verdict = "🟢  LOW RISK — Minor friction; flow is largely functional"
    lines.append(f"║  {verdict:<{W-4}}║")
    lines.append(footer())

    # ── Top Recommendations ───────────────────────────────────────────
    if analysis.get("all_recommendations"):
        lines.append("")
        lines.append(f"  TOP RECOMMENDATIONS  {'─'*(W-22)}")
        seen, rank = [], 1
        for rec in analysis["all_recommendations"]:
            if rec not in seen:
                seen.append(rec)
                parts = [rec[i:i+W-8] for i in range(0, len(rec), W-8)]
                for j, chunk in enumerate(parts):
                    lines.append(f"  {'  '+str(rank)+'.' if j==0 else '     '} {chunk}")
                rank += 1
                if rank > 5:
                    break

    report_text = "\n".join(lines)

    report_json = {
        "meta": {
            "tool": "Shadow User Bot v3",
            "target": "https://www.cuemath.com/",
            "run_at": datetime.now().isoformat(),
        },
        "summary": {
            "drop_off_probability": analysis["drop_off_probability"],
            "drop_off_risk": dp_label,
            "friction_score": analysis["friction_score"],
            "biggest_issue": analysis["biggest_issue"],
            "cta_failure": analysis.get("cta_failure", False),
            "time_to_first_value": analysis.get("time_to_first_value", "NOT ACHIEVED"),
            "any_value_detected": analysis.get("any_value_detected", False),
            "step_count": analysis["step_count"],
            "total_time_s": analysis["total_time_s"],
            "max_form_fields": analysis["max_form_fields"],
            "lcp_ms": analysis.get("lcp_ms"),
            "fcp_ms": analysis.get("fcp_ms"),
            "all_risks": analysis["all_risks"],
            "behavioral_diagnosis": analysis.get("behavioral_diagnosis", []),
            "top_recommendations": list(dict.fromkeys(analysis.get("all_recommendations", [])))[:5],
        },
        "steps": [
            {
                "step": s["step"],
                "name": s["name"],
                "url": s["url"],
                "load_time_s": s.get("load_time", 0),
                "time_spent_s": s.get("time_spent", 0),
                "input_fields": s.get("input_fields", 0),
                "cta_count": s.get("cta_count", 0),
                "value_detected": s.get("value_detected", False),
                "value_signal": s.get("value_signal"),
                "modal_opened": s.get("modal_opened"),
                "url_changed": s.get("url_changed"),
                "perf": s.get("perf"),
                "scroll_info": s.get("scroll_info"),
                "screenshot": s.get("screenshot"),
                "risks": s["risks"],
                "observations": s["observations"],
                "recommendations": s.get("recommendations", []),
                "score_penalty": s["score_penalty"],
            }
            for s in analysis["enriched_steps"]
        ],
    }

    return report_text, report_json