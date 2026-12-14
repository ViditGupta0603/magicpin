"""Deterministic, grounded message composer — one strategy per trigger kind.

This is both the always-available fallback and the 'brief' the LLM improves on.
Every fact used comes from the 4 contexts (or is computed here and registered via ctx.derive).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..util import fmt_date, human, indian_int, pct, first_sentence
from .context import METRIC_HI, Ctx


@dataclass
class Draft:
    body: str
    cta: str                       # binary_yes_stop | open_ended | multi_choice_slot | none
    lever: str
    anchor: str                    # main verifiable fact
    promise: str                   # what we offered to do (used in follow-ups)
    rationale: str = ""
    template_name: str = ""
    template_params: list[str] = field(default_factory=list)


YES = {"en": "Reply YES and I'll have it ready in 10 min.", "hi": "Reply YES — 10 min mein ready kar dungi."}


def _yes(c: Ctx, en: str | None = None, hi: str | None = None) -> str:
    return c.t(en or YES["en"], hi or YES["hi"])


def _metric_word(m: str) -> str:
    return METRIC_HI.get(m, human(m))


def _perf_line(c: Ctx) -> str:
    p = c.perf
    if p.get("views") is not None and p.get("calls") is not None:
        return c.t(f"last 30 days: {indian_int(p['views'])} profile views, {p['calls']} calls",
                   f"pichhle 30 din: {indian_int(p['views'])} profile views, {p['calls']} calls")
    return ""


# =============================================================================
# KNOWLEDGE
# =============================================================================

def knowledge(c: Ctx) -> Draft:
    p = c.payload
    if c.kind == "category_seasonal" and p.get("trends"):
        return category_seasonal(c)
    item = c.digest(p.get("top_item_id") or p.get("digest_item_id") or p.get("alert_id"))
    if not item:
        fallback_kinds = {"research_digest": ("research",), "regulation_change": ("compliance",),
                          "cde_opportunity": ("cde",), "supply_alert": ("alert", "supply"),
                          "category_seasonal": ("seasonal",)}
        item = c.digest_of_kind(fallback_kinds.get(c.kind, ("research",)))
    if not item:
        return generic(c)
    src, title = item.get("source", ""), item.get("title", "")
    ik = item.get("kind", "")

    if ik == "research" or c.kind == "research_digest":
        cohort = c.cohort_for(item.get("patient_segment"))
        who = (c.t(f"your {cohort[1]} {cohort[0]} {c.audience}", f"aapke {cohort[1]} {cohort[0]} {c.audience}")
               if cohort else c.t(f"your {c.audience}", f"aapke {c.audience}"))
        trial = f" ({indian_int(item['trial_n'])}-{c.audience[:-1] if c.audience.endswith('s') else c.audience} trial)" if item.get("trial_n") else ""
        detail = first_sentence(item.get("summary", ""))
        body = c.t(
            f"{c.sal}, new in {src}: {title}{trial}. This one maps directly to {who}. "
            + (f"Key line: {detail} " if detail else "")
            + "Want me to send a 2-line summary plus a WhatsApp explainer you can forward to them? Reply YES.",
            f"{c.sal}, {src} mein nayi finding: {title}{trial}. Ye seedha {who} pe lagti hai. "
            + (f"Key point: {detail} " if detail else "")
            + "2-line summary + unke liye forward karne layak WhatsApp explainer bhej doon? Reply YES.")
        return Draft(body, "binary_yes_stop", "curiosity+reciprocity", f"{src}: {title}",
                     "summary + patient-education WhatsApp draft")

    if ik == "compliance" or c.kind == "regulation_change":
        dl = p.get("deadline_iso")
        days = c.days_until(dl) if dl else None
        when = ""
        if dl:
            when = c.t(f" Deadline: {fmt_date(dl)}", f" Deadline: {fmt_date(dl)}")
            if days is not None and days >= 0:
                c.derive(days)
                when += c.t(f" ({days} days left).", f" ({days} din bache).")
            else:
                when += "."
        detail = first_sentence(item.get("summary", ""))
        body = c.t(
            f"{c.sal}, compliance heads-up from {src}: {title}.{when} "
            + (f"{detail} " if detail else "")
            + f"Want a 5-point checklist mapped to {c.biz}? Reply YES.",
            f"{c.sal}, {src} se compliance update: {title}.{when} "
            + (f"{detail} " if detail else "")
            + f"{c.biz} ke liye 5-point checklist bana ke bhej doon? Reply YES.")
        return Draft(body, "binary_yes_stop", "loss_aversion", f"{src}: {title}", "compliance checklist")

    if ik == "cde" or c.kind == "cde_opportunity":
        bits = []
        if p.get("credits"):
            bits.append(c.t(f"{p['credits']} CDE credits", f"{p['credits']} CDE credits"))
        if p.get("fee"):
            bits.append(c.t(f"fee: {human(p['fee'])}", f"fee: {human(p['fee'])}"))
        extra = f" — {', '.join(bits)}" if bits else ""
        body = c.t(f"{c.sal}, {title}{extra} ({src}). Worth blocking the slot? Reply YES and I'll keep the details ready.",
                   f"{c.sal}, {title}{extra} ({src}). Slot block karna chahenge? Reply YES, details ready rakhti hoon.")
        return Draft(body, "binary_yes_stop", "curiosity", f"{title}{extra}", "CDE session details")

    if ik in ("alert", "supply") or c.kind == "supply_alert":
        mol = p.get("molecule")
        batches = p.get("affected_batches") or []
        mfr = p.get("manufacturer")
        specifics = ""
        if mol and batches:
            specifics = c.t(f" {mol.capitalize()} batches {', '.join(batches)}" + (f" ({mfr})" if mfr else "") + " are affected.",
                            f" {mol.capitalize()} ke batches {', '.join(batches)}" + (f" ({mfr})" if mfr else "") + " affected hain.")
        reason = first_sentence(item.get("summary", ""))
        chronic = c.agg_count("chronic")
        who = (c.t(f"your {chronic[1]} {chronic[0]} customers", f"aapke {chronic[1]} {chronic[0]} customers")
               if chronic else c.t("affected customers", "affected customers"))
        body = c.t(
            f"{c.sal}, urgent from {src}: {title}.{specifics} {reason} "
            f"Shall I draft a short WhatsApp note for {who} on the replacement? Reply YES.",
            f"{c.sal}, {src} ka urgent alert: {title}.{specifics} {reason} "
            f"{who} ke liye replacement wala short WhatsApp note draft kar doon? Reply YES.")
        return Draft(re.sub(r"\s+", " ", body), "binary_yes_stop", "loss_aversion", f"{src}: {title}",
                     "customer WhatsApp note on the recall")

    # trend / tech / seasonal digest items
    detail = first_sentence(item.get("summary", ""))
    body = c.t(f"{c.sal}, from {src}: {title}. " + (f"{detail} " if detail else "")
               + f"Want me to turn this into one concrete step for {c.biz}? Reply YES.",
               f"{c.sal}, {src} se: {title}. " + (f"{detail} " if detail else "")
               + f"Isse {c.biz} ke liye ek concrete step bana doon? Reply YES.")
    return Draft(body, "binary_yes_stop", "curiosity", f"{src}: {title}", "one concrete action plan")


def _trend_str(t: str) -> str:
    m = re.match(r"(.+?)_demand_([+-]\d+)", t)
    if not m:
        return human(t)
    return f"{human(m.group(1))} {m.group(2)}%"


def category_seasonal(c: Ctx) -> Draft:
    p = c.payload
    trends = [_trend_str(t) for t in p.get("trends", [])][:4]
    season = human(p.get("season", "this season"))
    body = c.t(
        f"{c.sal}, the {season} demand shift has started: {', '.join(trends)}. "
        "Restocking and moving these to the front shelf now captures the early weeks. "
        f"Want a restock list for {c.biz} plus a Google post announcing it? Reply YES.",
        f"{c.sal}, {season} ka demand shift shuru ho gaya: {', '.join(trends)}. "
        "Abhi restock karke inhe front shelf pe laana sabse fayde ka hai. "
        f"{c.biz} ke liye restock list + ek Google post draft kar doon? Reply YES.")
    return Draft(body, "binary_yes_stop", "loss_aversion", ", ".join(trends), "restock list + Google post")


# =============================================================================
# PERFORMANCE
# =============================================================================

def _pick_delta(c: Ctx, positive: bool) -> tuple[str, float] | None:
    d = c.perf.get("delta_7d") or {}
    items = [(k.replace("_pct", ""), v) for k, v in d.items() if isinstance(v, (int, float))]
    items = [x for x in items if (x[1] > 0 if positive else x[1] < 0)]
    if not items:
        return None
    items.sort(key=lambda x: (-x[1] if positive else x[1], x[0]))
    return items[0]


def _peer_compare(c: Ctx, metric: str) -> str:
    peer_key = {"calls": "avg_calls_30d", "views": "avg_views_30d", "directions": "avg_directions_30d", "ctr": "avg_ctr"}.get(metric)
    mine = c.perf.get(metric)
    peer = c.peer.get(peer_key) if peer_key else None
    if mine is None or peer is None:
        return ""
    if metric == "ctr":
        return c.t(f" Your CTR is {pct(mine)} vs the peer average of {pct(peer)}.",
                   f" Aapka CTR {pct(mine)} hai, peer average {pct(peer)}.")
    return c.t(f" Peer average is {indian_int(peer)} {metric} per 30 days; you're at {indian_int(mine)}.",
               f" Peers ka 30-din average {indian_int(peer)} {metric} hai, aapke {indian_int(mine)}.")


def _below_peer(c: Ctx) -> tuple[str, float] | None:
    pairs = {"calls": "avg_calls_30d", "views": "avg_views_30d", "directions": "avg_directions_30d", "ctr": "avg_ctr"}
    gaps = []
    for m, pk in pairs.items():
        mine, peer = c.perf.get(m), c.peer.get(pk)
        if isinstance(mine, (int, float)) and isinstance(peer, (int, float)) and peer > 0 and mine < peer:
            gaps.append(((peer - mine) / peer, m))
    if not gaps:
        return None
    gaps.sort(key=lambda x: (-x[0], x[1]))
    return gaps[0][1], gaps[0][0]


def perf_dip(c: Ctx) -> Draft:
    p = c.payload
    metric, delta = p.get("metric"), p.get("delta_pct")
    if metric is None or delta is None:
        picked = _pick_delta(c, positive=False)
        if picked:
            metric, delta = picked
    offer, _ = c.best_offer()
    offer_line = c.t(f" Quickest lever: push '{offer}' with a fresh Google post.",
                     f" Sabse fast lever: '{offer}' ko ek fresh Google post se push karna.") if offer else ""
    if metric and delta is not None:
        base = p.get("vs_baseline")
        win = human(p.get("window", "7d")).replace("7d", "7 days")
        base_line = c.t(f" (baseline: {base})", f" (baseline {base} thi)") if base is not None else ""
        head = c.t(f"{c.sal}, your {_metric_word(metric)} dropped {pct(delta)} in the last {win}{base_line}.",
                   f"{c.sal}, pichhle {win.replace('days', 'din')} mein aapke {_metric_word(metric)} {pct(delta)} gire hain{base_line}.")
        body = head + _peer_compare(c, metric) + offer_line + " " + c.t(
            "I'll draft the post — reply YES.", "Post main draft kar deti hoon — reply YES.")
        return Draft(re.sub(r"\s+", " ", body), "binary_yes_stop", "loss_aversion", f"{metric} {pct(delta)} down",
                     f"Google post pushing {offer or 'your top service'}")
    gap = _below_peer(c)
    if gap:
        metric = gap[0]
        head = c.t(f"{c.sal}, one number is trailing your peers:", f"{c.sal}, ek number peers se peeche hai:")
        body = head + _peer_compare(c, metric) + offer_line + " " + c.t(
            "I'll draft the post — reply YES.", "Post main draft kar deti hoon — reply YES.")
        return Draft(re.sub(r"\s+", " ", body), "binary_yes_stop", "loss_aversion", f"{metric} below peer",
                     f"Google post pushing {offer or 'your top service'}")
    # flagged as a dip, but the data shows no dip and no peer gap -> say so honestly
    d = c.perf.get("delta_7d") or {}
    ups = ", ".join(f"{_metric_word(k.replace('_pct', ''))} +{pct(v)}" for k, v in sorted(d.items()) if isinstance(v, (int, float)) and v > 0)
    vs = _peer_compare(c, "views").strip()
    body = c.t(f"{c.sal}, a dip alert fired for {c.biz}, but I checked: this week is actually up ({ups}). {vs} "
               "Nothing to fix right now. Reply YES if you want me to watch calls and ping you only if they actually fall.",
               f"{c.sal}, {c.biz} ke liye dip alert aaya, par maine check kiya: is hafte numbers upar hain ({ups}). {vs} "
               "Abhi kuch fix karne ki zaroorat nahi. YES bhejiye to main calls pe nazar rakhungi aur sirf asli dip pe hi ping karungi.")
    return Draft(re.sub(r"\s+", " ", body), "binary_yes_stop", "trust+judgment", f"week up: {ups}", "calls watch")


def perf_spike(c: Ctx) -> Draft:
    p = c.payload
    metric, delta = p.get("metric"), p.get("delta_pct")
    if metric is None or delta is None:
        picked = _pick_delta(c, positive=True)
        if picked:
            metric, delta = picked
    if not metric:
        return milestone(c)
    driver = p.get("likely_driver")
    win = human(p.get("window", "7d")).replace("7d", "7 days")
    drv = c.t(f" Likely driver: your {human(driver)}.", f" Sabse likely wajah: aapka {human(driver)}.") if driver else ""
    base = p.get("vs_baseline")
    base_line = c.t(f" (baseline {base})", f" (baseline {base})") if base is not None else ""
    body = c.t(
        f"{c.sal}, {_metric_word(metric)} are up {pct(delta)} in the last {win}{base_line}.{drv} "
        f"Momentum like this fades in 1-2 weeks unless you follow up. Want me to draft a follow-up post " + ("on the same theme" if driver else "on whatever is working") + "? Reply YES.",
        f"{c.sal}, pichhle {win.replace('days', 'din')} mein {_metric_word(metric)} {pct(delta)} upar gaye{base_line}.{drv} "
        f"Aisa momentum follow-up na ho to 1-2 hafte mein utar jaata hai. " + ("Isi theme pe" if driver else "Jo abhi kaam kar raha hai usi pe") + " ek follow-up post draft karun? Reply YES.")
    return Draft(body, "binary_yes_stop", "social_proof+momentum", f"{metric} +{pct(delta)}", "follow-up post on the same theme")


def seasonal_perf_dip(c: Ctx) -> Draft:
    p = c.payload
    metric, delta = p.get("metric", "views"), p.get("delta_pct")
    beat = c.seasonal_beat(str(p.get("season_note", "")))
    note = beat.get("note") if beat else human(p.get("season_note", ""))
    members = c.agg.get("active_members") or c.agg.get("total_unique_ytd")
    who = c.t(f"your {indian_int(members)} existing {c.audience}", f"aapke {indian_int(members)} existing {c.audience}") if members else c.t(f"your existing {c.audience}", f"aapke existing {c.audience}")
    dl = c.t(f"{_metric_word(metric)} are down {pct(delta)} this week", f"is hafte {_metric_word(metric)} {pct(delta)} neeche hain") if delta is not None else c.t("numbers are softer this week", "is hafte numbers thode soft hain")
    body = c.t(
        f"{c.sal}, {dl} — this is the expected seasonal pattern ({note}), not something you did wrong. "
        f"Better use of this window: retention. Want a check-in message for {who}? Reply YES.",
        f"{c.sal}, {dl} — ye expected seasonal pattern hai ({note}), aapki galti nahi. "
        f"Is window mein retention pe focus best hai. {who} ke liye ek check-in message draft karun? Reply YES.")
    return Draft(body, "binary_yes_stop", "reframe+effort", note or "seasonal dip", "member check-in message")


def milestone(c: Ctx) -> Draft:
    p = c.payload
    now_v, target = p.get("value_now"), p.get("milestone_value")
    if now_v is not None and target is not None:
        gap = c.derive(target - now_v)
        metric = human(p.get("metric", "reviews")).replace("review count", "reviews")
        body = c.t(
            f"{c.sal}, you're at {indian_int(now_v)} {metric} — just {indian_int(gap)} away from {indian_int(target)}. "
            f"A short thank-you + review request to recent happy {c.audience} usually closes that gap within days. Want me to draft it? Reply YES.",
            f"{c.sal}, aap {indian_int(now_v)} {metric} pe ho — {indian_int(target)} se sirf {indian_int(gap)} door. "
            f"Recent happy {c.audience} ko ek chhota thank-you + review request bhejne se ye gap jaldi bhar jaata hai. Draft karun? Reply YES.")
        return Draft(body, "binary_yes_stop", "goal_gradient", f"{now_v}/{target} {metric}", "review-request message")
    pl = _perf_line(c)
    body = c.t(
        f"{c.sal}, solid run for {c.biz} — {pl}. Next milestone worth chasing is fresh reviews; "
        f"want me to draft a review request for recent {c.audience}? Reply YES.",
        f"{c.sal}, {c.biz} ka run accha chal raha hai — {pl}. Agla milestone fresh reviews hai; "
        f"recent {c.audience} ke liye review request draft karun? Reply YES.")
    return Draft(body, "binary_yes_stop", "goal_gradient", pl, "review-request message")


def review_theme(c: Ctx) -> Draft:
    p = dict(c.payload)
    if not p.get("theme"):
        neg = [r for r in c.merchant.get("review_themes", []) if r.get("sentiment") == "neg"]
        if neg:
            p = {"theme": neg[0]["theme"], "occurrences_30d": neg[0].get("occurrences_30d"),
                 "common_quote": neg[0].get("common_quote")}
    if not p.get("theme"):
        return generic(c)
    occ = p.get("occurrences_30d")
    quote = p.get("common_quote")
    occ_s = c.t(f"{occ} reviews in the last 30 days mention", f"pichhle 30 din mein {occ} reviews mein") if occ else c.t("Recent reviews mention", "recent reviews mein")
    q = f' ("{quote}")' if quote else ""
    body = c.t(
        f"{c.sal}, {occ_s} {human(p['theme'])}{q}. Left unanswered, this becomes the first thing new {c.audience} read. "
        "Want me to draft a calm public reply plus one internal fix to mention? Reply YES.",
        f"{c.sal}, {occ_s} {human(p['theme'])} ki baat aayi hai{q}. Jawab na mila to naye {c.audience} sabse pehle yahi padhenge. "
        "Ek shaant public reply + ek internal fix draft kar doon? Reply YES.")
    return Draft(body, "binary_yes_stop", "loss_aversion+effort", f"{occ} x {human(p['theme'])}", "review reply draft")


# =============================================================================
# MARKET
# =============================================================================

def competitor(c: Ctx) -> Draft:
    p = c.payload
    offer, _ = c.best_offer()
    est = c.identity.get("established_year")
    if p.get("competitor_name"):
        dist = f"{p['distance_km']} km" if p.get("distance_km") is not None else c.t("nearby", "paas mein")
        opened = f" ({fmt_date(p['opened_date'])})" if p.get("opened_date") else ""
        theirs = c.t(f" and is advertising '{p['their_offer']}'", f" aur '{p['their_offer']}' chala raha hai") if p.get("their_offer") else ""
        trust = c.t(f" Rather than matching price, lead with what they can't copy — {c.biz} since {est}.",
                    f" Price match karne ke bajaye wo dikhaiye jo wo copy nahi kar sakte — {c.biz}, since {est}.") if est else ""
        mine = c.t(f" Your '{offer}' stays.", f" Aapka '{offer}' wahi rahe.") if offer and offer in c.active_offers else ""
        body = c.t(f"{c.sal}, {p['competitor_name']} opened {dist} away{opened}{theirs}.{trust}{mine} "
                   "Want me to draft a trust-first Google post this week? Reply YES.",
                   f"{c.sal}, {p['competitor_name']} {dist} door khula hai{opened}{theirs}.{trust}{mine} "
                   "Is hafte ek trust-first Google post draft karun? Reply YES.")
        return Draft(body, "binary_yes_stop", "loss_aversion+judgment", f"{p['competitor_name']} {dist}", "trust-first Google post")
    loc = c.locality
    body = c.t(
        f"{c.sal}, a new listing in your category just went live near {loc}. The first 2-3 weeks decide who shows up higher in local search. "
        + (f"A fresh post on '{offer}' keeps you on top. " if offer else "")
        + "Want me to draft it? Reply YES.",
        f"{c.sal}, {loc} ke paas aapki category mein ek nayi listing live hui hai. Pehle 2-3 hafte decide karte hain ki local search mein upar kaun dikhega. "
        + (f"'{offer}' pe ek fresh post aapko upar rakhega. " if offer else "")
        + "Draft karun? Reply YES.")
    return Draft(body, "binary_yes_stop", "loss_aversion", f"new listing near {loc}", "fresh Google post")


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:] if s else s


FESTIVE_WORDS = ["bridal", "package", "festive", "family", "membership", "annual", "combo", "gift", "brunch", "health card"]


def festival(c: Ctx) -> Draft:
    p = c.payload
    fest = p.get("festival")
    offer, _ = c.best_offer(FESTIVE_WORDS)
    if fest:
        days = p.get("days_until")
        date_s = f" ({fmt_date(p['date'])})" if p.get("date") else ""
        beat = c.seasonal_beat("oct nov" if fest.lower() in ("diwali", "dussehra") else "")
        note = f" {_cap(beat['note'])}." if beat else ""
        if days is not None and days > 45:
            body = c.t(
                f"{c.sal}, {fest}{date_s} is {days} days out — too early to promote, right time to plan.{note} "
                + (f"I can sketch a festive package around '{offer}' so it's ready when bookings open. " if offer else "")
                + "Want the draft plan? Reply YES.",
                f"{c.sal}, {fest}{date_s} abhi {days} din door hai — promote karne ke liye jaldi, plan karne ka sahi time.{note} "
                + (f"'{offer}' ke around ek festive package sketch kar deti hoon taaki bookings khulte hi ready ho. " if offer else "")
                + "Draft plan bhejun? Reply YES.")
        else:
            dtxt = c.t(f"is {days} days away", f"sirf {days} din door hai") if days is not None else c.t("is coming up", "aa raha hai")
            body = c.t(f"{c.sal}, {fest}{date_s} {dtxt}.{note} "
                       + (f"A '{offer}' festive post now catches the planners. " if offer else "")
                       + "Want me to draft it? Reply YES.",
                       f"{c.sal}, {fest}{date_s} {dtxt}.{note} "
                       + (f"Abhi '{offer}' wala festive post planners ko pakadta hai. " if offer else "")
                       + "Draft karun? Reply YES.")
        return Draft(body, "binary_yes_stop", "urgency+planning", f"{fest}{date_s}", "festive package plan")
    beat = c.seasonal_beat()
    festive = beat and re.search(r"festiv|wedding|diwali|holi|eid|christmas|navratri", beat.get("note", ""), re.I)
    note = f" ({beat['note']})" if festive else ""
    body = c.t(f"{c.sal}, festive season is coming up{note}. "
               + (f"A festive version of '{offer}' set up now is ready before the rush. " if offer else "")
               + "Want me to draft it? Reply YES.",
               f"{c.sal}, festive season aa raha hai{note}. "
               + (f"'{offer}' ka festive version abhi set ho jaye to rush se pehle ready rahega. " if offer else "")
               + "Draft karun? Reply YES.")
    return Draft(body, "binary_yes_stop", "planning", "festive season", "festive offer draft")


def ipl(c: Ctx) -> Draft:
    p = c.payload
    match = p.get("match", "today's match")
    time_s = ""
    if p.get("match_time_iso"):
        m = re.search(r"T(\d{2}):(\d{2})", p["match_time_iso"])
        if m:
            h, mi = int(m.group(1)), m.group(2)
            time_s = f" {h - 12 if h > 12 else h}:{mi}{'pm' if h >= 12 else 'am'}"
    venue = f", {p['venue']}" if p.get("venue") else ""
    weeknight = p.get("is_weeknight")
    combo, _ = c.best_offer(["match", "combo"])
    if weeknight is False and combo and re.search(r"tue|wed|thu|weekday|mon-fri", combo, re.I):
        valid = [o for o in c.active_offers if not re.search(r"tue|wed|thu|weekday|mon-fri", o, re.I)]
        cat = [o.get("title") for o in c.category.get("offer_catalog", [])
               if o.get("title") and re.search(r"match|combo|delivery", o["title"], re.I)
               and not re.search(r"tue|wed|thu|weekday", o["title"], re.I)]
        combo = (valid or cat or [None])[0]
    beat = c.seasonal_beat("mar apr")
    if weeknight is False:
        why = c.t(" Weekend match nights usually pull people to watch at home, not dine out" + (f" ({beat['note']})" if beat else "") + ".",
                  " Weekend match nights pe log ghar pe dekhte hain, dine-in kam hota hai" + (f" ({beat['note']})" if beat else "") + ".")
        body = c.t(f"{c.sal}, {match} tonight{time_s}{venue}.{why} So I'd skip a dine-in discount and push delivery: "
                   + (f"'{combo}' as a match-night delivery post. " if combo else "a match-night delivery post. ")
                   + "Want it live by 6pm? Reply YES.",
                   f"{c.sal}, aaj {match} hai ({time_s.strip()}{venue}).{why} Isliye dine-in discount ke bajaye delivery push karein: "
                   + (f"'{combo}' ko match-night delivery post ke roop mein. " if combo else "ek match-night delivery post. ")
                   + "6 baje tak live kar doon? Reply YES.")
        lever = "judgment"
    else:
        body = c.t(f"{c.sal}, {match} tonight{time_s}{venue} — weeknight matches are your best dine-in window. "
                   + (f"Push '{combo}' in a post before 5pm? " if combo else "Push a match-night offer before 5pm? ")
                   + "Reply YES.",
                   f"{c.sal}, aaj {match} hai ({time_s.strip()}{venue}) — weeknight match aapka best dine-in window hai. "
                   + (f"5 baje se pehle '{combo}' ka post daal dein? " if combo else "5 baje se pehle match-night offer post karein? ")
                   + "Reply YES.")
        lever = "urgency"
    return Draft(body, "binary_yes_stop", lever, f"{match}{time_s}", "match-night post")


# =============================================================================
# ACCOUNT
# =============================================================================

def renewal(c: Ctx) -> Draft:
    p = c.payload
    sub = c.merchant.get("subscription") or {}
    days = p.get("days_remaining", sub.get("days_remaining"))
    plan = p.get("plan", sub.get("plan", ""))
    amt = p.get("renewal_amount")
    amt_s = c.t(f" (renewal: ₹{indian_int(amt)})", f" (renewal ₹{indian_int(amt)})") if amt else ""
    pl = _perf_line(c)
    body = c.t(
        f"{c.sal}, your {plan} plan ends in {days} days{amt_s}. "
        + (f"For context, {pl} came through it. " if pl else "")
        + "A lapse pauses that visibility. Want me to start the renewal here on WhatsApp? Reply YES.",
        f"{c.sal}, aapka {plan} plan {days} din mein khatam ho raha hai{amt_s}. "
        + (f"Context ke liye: {pl} isi se aaye. " if pl else "")
        + "Lapse hua to ye visibility ruk jayegi. Renewal yahin WhatsApp pe shuru kar doon? Reply YES.")
    return Draft(re.sub(r"\s+", " ", body), "binary_yes_stop", "loss_aversion", f"{plan} ends in {days} days", "renewal")


def gbp_unverified(c: Ctx) -> Draft:
    p = c.payload
    up = p.get("estimated_uplift_pct")
    path = human(p.get("verification_path", "")).replace(" or ", " / ")
    up_s = c.t(f" — verified listings get an estimated {pct(up)} more views", f" — verified listings ko estimated {pct(up)} zyada views milte hain") if up else ""
    body = c.t(f"{c.sal}, {c.biz}'s Google profile is still unverified{up_s}. "
               + (f"Verification is via {path}. " if path else "")
               + "I'll walk you through it in 2 minutes — reply YES.",
               f"{c.sal}, {c.biz} ka Google profile abhi unverified hai{up_s}. "
               + (f"Verification {path} se hota hai. " if path else "")
               + "2 min mein steps karwa deti hoon — reply YES.")
    return Draft(body, "binary_yes_stop", "loss_aversion+effort", "unverified GBP", "verification walkthrough")


def dormant(c: Ctx) -> Draft:
    p = c.payload
    days = p.get("days_since_last_merchant_message")
    topic = human(p.get("last_topic", "")) if p.get("last_topic") else ""
    picked = _pick_delta(c, positive=True) or _pick_delta(c, positive=False)
    news = ""
    if picked:
        m, d = picked
        news = c.t(f" Quick update: {_metric_word(m)} are {'up' if d > 0 else 'down'} {pct(d)} this week.",
                   f" Quick update: is hafte {_metric_word(m)} {pct(d)} {'upar' if d > 0 else 'neeche'} hain.")
    gap = c.t(f"it's been {days} days since we spoke" + (f" (last topic: {topic})" if topic else ""),
              f"{days} din se baat nahi hui" + (f" (last topic: {topic})" if topic else "")) if days else c.t("it's been a while", "kaafi time ho gaya")
    body = c.t(f"{c.sal}, {gap}.{news} One question: what's the one thing you'd want more of this month — calls, walk-ins or reviews? Just reply with one word.",
               f"{c.sal}, {gap}.{news} Ek sawaal: is mahine aapko sabse zyada kya chahiye — calls, walk-ins ya reviews? Bas ek word reply kijiye.")
    return Draft(body, "open_ended", "curiosity+ask", news.strip() or gap, "plan for the chosen goal")


def winback_merchant(c: Ctx) -> Draft:
    p = c.payload
    bits = []
    if p.get("days_since_expiry") is not None:
        bits.append(c.t(f"your plan lapsed {p['days_since_expiry']} days ago", f"aapka plan {p['days_since_expiry']} din pehle lapse hua"))
    if p.get("perf_dip_pct") is not None:
        bits.append(c.t(f"views are down {pct(p['perf_dip_pct'])} since", f"tab se views {pct(p['perf_dip_pct'])} neeche"))
    if p.get("lapsed_customers_added_since_expiry"):
        bits.append(c.t(f"{p['lapsed_customers_added_since_expiry']} more customers have lapsed",
                        f"{p['lapsed_customers_added_since_expiry']} aur customers lapse ho gaye"))
    body = c.t(f"{c.sal}, " + "; ".join(bits) + ". Reactivating lets me start with a win-back message to exactly those customers. Shall I set it up? Reply YES.",
               f"{c.sal}, " + "; ".join(bits) + ". Reactivate karte hi main sabse pehle unhi customers ko win-back message bhejungi. Set up karun? Reply YES.")
    return Draft(body, "binary_yes_stop", "loss_aversion", "; ".join(bits), "reactivation + win-back message")


# =============================================================================
# PLANNING
# =============================================================================

def _matched_offer(c: Ctx, words: list[str]) -> str | None:
    stop = {"package", "program", "plan", "summer", "camp", "bulk", "new", "the", "and", "for"}
    own = set(c.biz.lower().split())                 # 'yoga' for Zen Yoga Studio is not a signal
    kws = [w.lower() for w in words if len(w) > 3 and w.lower() not in stop and w.lower() not in own]
    for k in kws:
        for title in c.active_offers + [o.get("title", "") for o in c.category.get("offer_catalog", [])]:
            if k in title.lower():
                return title
    return None


def planning(c: Ctx) -> Draft:
    p = c.payload
    topic = human(p.get("intent_topic", "your plan"))
    last = p.get("merchant_last_message")
    offer = _matched_offer(c, topic.split())
    reach = c.agg.get("total_unique_ytd") or c.agg.get("active_members")
    echo = c.t(f'following up on "{last}" — ', f'aapke "{last}" pe — ') if last else ""
    parts = [c.t(f"here's a first draft for the {topic}:", f"{topic} ka first draft ready hai:")]
    n = 1
    if offer:
        parts.append(c.t(f"(1) anchor offer: {offer};", f"(1) anchor offer: {offer};"))
        n = 2
    parts.append(c.t(f"({n}) launch with a Google post" + (f" + WhatsApp to your {indian_int(reach)} {c.audience}" if reach else "") + ";",
                     f"({n}) launch: Google post" + (f" + aapke {indian_int(reach)} {c.audience} ko WhatsApp" if reach else "") + ";"))
    parts.append(c.t(f"({n + 1}) I track calls and enquiries weekly.", f"({n + 1}) calls aur enquiries main weekly track karungi."))
    body = c.t(f"{c.sal}, {echo}" + " ".join(parts) + " Reply YES to go live, or tell me what to change.",
               f"{c.sal}, {echo}" + " ".join(parts) + " Live karne ke liye YES bhejiye, ya bataiye kya badalna hai.")
    return Draft(body, "binary_yes_stop", "effort_externalization", topic, f"{topic} launch")


def curious_ask(c: Ctx) -> Draft:
    trends = c.category.get("trend_signals", [])
    hook = ""
    if trends:
        t = sorted(trends, key=lambda x: -(x.get("delta_yoy") or 0))[0]
        if t.get("delta_yoy"):
            hook = c.t(f" Across your category, '{t['query']}' searches are up {pct(t['delta_yoy'])} YoY — curious if you're seeing that too.",
                       f" Aapki category mein '{t['query']}' searches {pct(t['delta_yoy'])} YoY badhe hain — curious hoon aapke yahan bhi aisa hai kya.")
    body = c.t(f"{c.sal}, quick one: which service did {c.audience} ask for most this week?{hook} "
               "Reply with just the name — I'll build this week's post and offer around it.",
               f"{c.sal}, ek quick sawaal: is hafte {c.audience} ne sabse zyada kaunsi service maangi?{hook} "
               "Bas naam reply kijiye — is hafte ka post aur offer usi pe bana dungi.")
    return Draft(body, "open_ended", "ask+curiosity", hook.strip() or "weekly ask", "post + offer on the named service")


def generic(c: Ctx) -> Draft:
    pl = _perf_line(c)
    offer, _ = c.best_offer()
    what = human(c.kind)
    body = c.t(f"{c.sal}, a {what} update came in for {c.biz}" + (f" — {pl}" if pl else "") + ". "
               + (f"Simplest next step: a fresh post on '{offer}'. " if offer else "")
               + "Want me to draft it? Reply YES.",
               f"{c.sal}, {c.biz} ke liye {what} update aaya hai" + (f" — {pl}" if pl else "") + ". "
               + (f"Sabse simple next step: '{offer}' pe ek fresh post. " if offer else "")
               + "Draft karun? Reply YES.")
    return Draft(body, "binary_yes_stop", "effort_externalization", pl or what, "fresh Google post")


# =============================================================================
# CUSTOMER-FACING (send_as = merchant_on_behalf)
# =============================================================================

def _cust_greet(c: Ctx) -> str:
    return c.t(f"Hi {c.cust_name}, {c.biz} here.", f"Hi {c.cust_name}, {c.biz} se.")


def _slots(c: Ctx, key: str = "available_slots") -> list[str]:
    return [s.get("label") for s in (c.payload.get(key) or []) if s.get("label")]


def _last_visit(c: Ctx) -> str | None:
    rel = (c.customer or {}).get("relationship") or {}
    return rel.get("last_visit")


def _cust_offer(c: Ctx, hints: list[str]) -> str | None:
    offer, src = c.best_offer(hints)
    return offer if src == "merchant" else None   # only merchant's own live offers go to customers


def cust_recall(c: Ctx) -> Draft:
    p = c.payload
    service = human(p.get("service_due", "")).replace("6 month", "6-month") if p.get("service_due") else ""
    last = p.get("last_service_date") or _last_visit(c)
    last_s = c.t(f" Your last visit was on {fmt_date(last)}", f" Aapki last visit {fmt_date(last)} ko thi") if last else ""
    due_s = c.t(f", so your {service} is due" if service else ", so you're due for your next visit",
                f", isliye {service} due hai" if service else ", isliye agli visit due hai")
    offer = _cust_offer(c, service.split() + ["clean", "check"])
    offer_s = c.t(f" {offer}.", f" {offer}.") if offer else ""
    slots = _slots(c)
    if slots:
        opts = " ".join(f"{i}) {s}" for i, s in enumerate(slots[:3], 1))
        cta = c.t(f" Open slots: {opts}. Reply {' or '.join(str(i) for i in range(1, len(slots[:3]) + 1))}, or send a time that suits you.",
                  f" Slots: {opts}. Reply {' ya '.join(str(i) for i in range(1, len(slots[:3]) + 1))}, ya apna time bata dijiye.")
        kind = "multi_choice_slot"
    else:
        cta = " " + (_hold(c) if c.slug in ("pharmacies", "restaurants") else c.t("Reply YES and we'll share this week's slots.", "Reply YES, is hafte ke slots bhej denge."))
        kind = "binary_yes_stop"
    body = _cust_greet(c) + last_s + due_s + "." + offer_s + cta
    return Draft(re.sub(r"\s+", " ", body), kind, "personal+convenience", last_s.strip() or "recall due", "book the slot")


def cust_appointment(c: Ctx) -> Draft:
    p = c.payload
    when = p.get("slot_label") or p.get("time_label") or ""
    svc = human(p.get("service", "")) if p.get("service") else ""
    detail = " — " + ", ".join(x for x in (svc, when) if x) if (svc or when) else ""
    body = c.t(f"{_cust_greet(c)} Reminder: your appointment is tomorrow{detail}. Reply 1 to confirm or 2 to reschedule.",
               f"{_cust_greet(c)} Reminder: aapka appointment kal hai{detail}. Confirm ke liye 1, reschedule ke liye 2 reply kijiye.")
    return Draft(body, "multi_choice_slot", "commitment", "appointment tomorrow", "confirm appointment")


def _hold(c: Ctx) -> str:
    if c.slug == "pharmacies":
        return c.t("Reply YES and we'll keep your regular items ready.", "Reply YES, aapka regular saamaan ready rakh dete hain.")
    if c.slug == "restaurants":
        return c.t("Reply YES and we'll reserve a table for you this week.", "Reply YES, is hafte aapke liye table rakh dete hain.")
    return c.t("Reply YES and we'll hold a slot for you this week.", "Reply YES, is hafte aapke liye slot rakh dete hain.")


def cust_lapsed(c: Ctx) -> Draft:
    p = c.payload
    days = p.get("days_since_last_visit")
    focus = human(p.get("previous_focus", "")) if p.get("previous_focus") else ""
    months = p.get("previous_membership_months")
    last = _last_visit(c)
    if days is not None:
        gap = c.t(f"It's been {days} days since your last visit", f"Aapki last visit ko {days} din ho gaye")
    elif last:
        gap = c.t(f"We last saw you on {fmt_date(last)}", f"Aapko last {fmt_date(last)} ko dekha tha")
    else:
        gap = c.t("We haven't seen you in a while", "Kaafi time se aapse mile nahi")
    prog = ""
    if focus and months:
        prog = c.t(f" — your {months} months of {focus} work is worth protecting", f" — aapke {months} mahine ke {focus} progress ko bachaana zaroori hai")
    elif focus:
        prog = c.t(f" — your {focus} goal is still very doable", f" — aapka {focus} goal abhi bhi pakka possible hai")
    offer = _cust_offer(c, ["month", "trial", "free", "comeback"])
    offer_s = c.t(f" To restart easy: {offer}.", f" Wapas shuru karne ke liye: {offer}.") if offer else ""
    body = f"{_cust_greet(c)} {gap}{prog}.{offer_s} {_hold(c)}"
    return Draft(re.sub(r"\s+", " ", body), "binary_yes_stop", "personal+loss_aversion", gap, "hold a slot")


def cust_refill(c: Ctx) -> Draft:
    p = c.payload
    mols = p.get("molecule_list") or []
    if not mols or c.slug != "pharmacies":
        return cust_recall(c)
    runout = p.get("stock_runs_out_iso")
    last = p.get("last_refill")
    recall_note = ""
    alert = c.digest_of_kind(("alert",))
    if alert:
        for m in mols:
            if m.lower() in (alert.get("title", "") + alert.get("summary", "")).lower() or m.lower() in str(alert.get("id", "")):
                recall_note = c.t(f" (we'll make sure your {m} is from unaffected batches)",
                                  f" ({m} ka stock recalled batches se alag hi denge)")
                break
    when = c.t(f" will run out around {fmt_date(runout)}", f" {fmt_date(runout)} ke aas-paas khatam ho jayengi") if runout else c.t(" are due for refill", " ka refill due hai")
    last_s = c.t(f" (last refill {fmt_date(last)})", f" (last refill {fmt_date(last)})") if last else ""
    deliver = c.t("Shall we deliver to your saved address? Reply YES.", "Saved address pe delivery bhej dein? Reply YES.") if p.get("delivery_address_saved") else c.t("Reply YES and we'll keep them packed for pickup.", "Reply YES, pickup ke liye pack kar denge.")
    body = c.t(f"{_cust_greet(c)} Your medicines ({', '.join(mols)}){when}{last_s}{recall_note}. {deliver}",
               f"{_cust_greet(c)} Aapki dawaiyan ({', '.join(mols)}){when}{last_s}{recall_note}. {deliver}")
    return Draft(body, "binary_yes_stop", "convenience+care", f"refill {', '.join(mols)}", "refill delivery")


def cust_trial(c: Ctx) -> Draft:
    p = c.payload
    td = p.get("trial_date")
    slots = _slots(c, "next_session_options")
    thanks = c.t(f" Thanks for trying the session on {fmt_date(td)}.", f" {fmt_date(td)} ko trial ke liye shukriya.") if td else ""
    if slots:
        cta = c.t(f" Your next session: {slots[0]}. Reply YES to lock it, or send a time that suits you.",
                  f" Agla session: {slots[0]}. Lock karne ke liye YES, ya apna time bata dijiye.")
    else:
        cta = c.t(" Reply YES and we'll share the next available session.", " Reply YES, agla session bhej dete hain.")
    body = _cust_greet(c) + thanks + cta
    return Draft(body, "binary_yes_stop", "commitment", thanks.strip() or "trial follow-up", "book next session")


def cust_wedding(c: Ctx) -> Draft:
    p = c.payload
    wd, days = p.get("wedding_date"), p.get("days_to_wedding")
    nxt = human(p.get("next_step_window_open", "")) if p.get("next_step_window_open") else ""
    w = c.t(f" Your wedding is on {fmt_date(wd)}", f" Aapki wedding {fmt_date(wd)} ko hai") if wd else ""
    d = c.t(f" ({days} days to go)", f" ({days} din baaki)") if days is not None else ""
    trial = c.t(f" and your trial is done ({fmt_date(p['trial_completed'])})", f" aur trial ho chuka hai ({fmt_date(p['trial_completed'])})") if p.get("trial_completed") else ""
    step = c.t(f". Next step: {nxt}", f". Agla step: {nxt}") if nxt else ""
    body = c.t(f"{_cust_greet(c)}{w}{d}{trial}{step}. Reply YES and we'll book your first sitting.",
               f"{_cust_greet(c)}{w}{d}{trial}{step}. Reply YES, pehli sitting book kar dete hain.")
    return Draft(body, "binary_yes_stop", "personal+planning", w.strip() or "wedding follow-up", "book first sitting")


# =============================================================================
# DISPATCH
# =============================================================================

MERCHANT_STRATEGY = {
    "research_digest": knowledge, "regulation_change": knowledge, "cde_opportunity": knowledge,
    "supply_alert": knowledge, "category_seasonal": knowledge,
    "perf_dip": perf_dip, "perf_spike": perf_spike, "seasonal_perf_dip": seasonal_perf_dip,
    "milestone_reached": milestone, "review_theme_emerged": review_theme,
    "competitor_opened": competitor, "festival_upcoming": festival, "ipl_match_today": ipl,
    "renewal_due": renewal, "gbp_unverified": gbp_unverified, "dormant_with_vera": dormant,
    "winback_eligible": winback_merchant,
    "active_planning_intent": planning, "curious_ask_due": curious_ask,
}

CUSTOMER_STRATEGY = {
    "recall_due": cust_recall, "appointment_tomorrow": cust_appointment,
    "customer_lapsed_soft": cust_lapsed, "customer_lapsed_hard": cust_lapsed, "winback_eligible": cust_lapsed,
    "chronic_refill_due": cust_refill, "trial_followup": cust_trial, "wedding_package_followup": cust_wedding,
}


def compose_template(c: Ctx) -> Draft:
    if c.customer_scope:
        fn = CUSTOMER_STRATEGY.get(c.kind, cust_recall)
    else:
        fn = MERCHANT_STRATEGY.get(c.kind, generic)
    d = fn(c)
    d.body = re.sub(r"\s+", " ", d.body).replace(" .", ".").replace("..", ".").strip()
    fam = c.family
    d.template_name = (f"merchant_{c.kind}_v1" if c.customer_scope else f"vera_{fam}_{c.kind}_v1")
    head = c.cust_name if c.customer_scope else c.sal
    d.template_params = [x for x in (head, d.anchor, d.promise) if x]
    if not d.rationale:
        d.rationale = (f"{c.kind} trigger; anchored on '{d.anchor}'; lever={d.lever}; "
                       f"single CTA aims for: {d.promise}. Language={'hi-en mix' if c.lang == 'hi' else 'en'}.")
    return d
