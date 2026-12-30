#!/usr/bin/env python3
"""100% READ-ONLY Facebook Page 2026 live engagement harvester over Winbox CDP.

Brief: O-20261230-2300-5ebb (CMO -> project_head-6b2eca7b, FbResearch2026)
Rules:
  - Strictly READ-ONLY: zero likes, comments, shares, follows, messages, or form submits.
  - Zero screenshots (pure DOM JS extraction over CDP).
  - Local loopback CDP only (http://127.0.0.1:<port> or http://localhost:<port>).
  - Opens ONE fresh tab inside try ... finally: page.close(); never touches other tabs or quits Chrome.
  - Mutes every <video>/<audio> immediately on load and on navigation.
  - Polite 2-4s random scroll jitter.
  - Aborts immediately on login wall, checkpoint, or CAPTCHA (never bypasses; exit 3).
  - Never logs cookies, tokens (ya29./eyJ/*_token), or response bodies.

Usage (on Winbox where Chrome CDP 127.0.0.1:9281 is running):
    C:\\Users\\passg\\mooniex\\org\\.venv\\Scripts\\python.exe docs\\plans\\fb-research-2026\\harvest_fb.py
    ... --cdp-url http://127.0.0.1:9281 --target-posts 15 --max-scrolls 18
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit, urlunsplit, parse_qsl, urlencode

from playwright.sync_api import sync_playwright, Page, TimeoutError as PWTimeout

TH_TZ = timezone(timedelta(hours=7))
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CDP_URL = "http://127.0.0.1:9281"
DEFAULT_OUT_DIR = REPO_ROOT / "Work" / "fb-research-2026"

# Redact tokens/secrets before anything is persisted or printed.
_SECRET_RE = re.compile(
    r"(ya29\.[\w-]+|eyJ[\w-]+(?:\.[\w-]+){0,2}|(?:access_token|fb_dtsg|lsd|token|sig|oh|oe)=[^&\s]+)",
    re.IGNORECASE,
)

# Strictly target pages from O-20261230-2300-5ebb.
TARGETS: list[dict[str, Any]] = [
    # Group A: CEO 6 primary pages
    {
        "idx": 1,
        "group": "A",
        "page_name": "เจ้าชายเทรดเดอร์: ปั้นพอร์ตเปลี่ยนชีวิต",
        "url": None,
        "search_query": "เจ้าชายเทรดเดอร์ ปั้นพอร์ตเปลี่ยนชีวิต",
    },
    {
        "idx": 2,
        "group": "A",
        "page_name": "Uhas.com เพื่อนแท้นักเทรด",
        "url": None,
        "search_query": "Uhas.com เพื่อนแท้นักเทรด",
    },
    {
        "idx": 3,
        "group": "A",
        "page_name": "Soukki Khamsouk Keosoulinh",
        "url": "https://www.facebook.com/soukki42896395",
        "search_query": "Soukki Khamsouk Keosoulinh",
    },
    {
        "idx": 4,
        "group": "A",
        "page_name": "Trading Edge เทรดตามวาฬ",
        "url": None,
        "search_query": "Trading Edge เทรดตามวาฬ",
    },
    {
        "idx": 5,
        "group": "A",
        "page_name": "Kem Life",
        "url": None,
        "search_query": "Kem Life",
    },
    {
        "idx": 6,
        "group": "A",
        "page_name": "เทรดกับแว่น",
        "url": "https://www.facebook.com/profile.php?id=100090451050594",
        "search_query": "เทรดกับแว่น",
    },
    # Group B: 4 cross-industry high-engagement pages
    {
        "idx": 7,
        "group": "B",
        "page_name": "ลงทุนแมน",
        "url": "https://www.facebook.com/longtunman",
        "search_query": "ลงทุนแมน",
    },
    {
        "idx": 8,
        "group": "B",
        "page_name": "Money Buffalo",
        "url": "https://www.facebook.com/moneybuffalo",
        "search_query": "Money Buffalo",
    },
    {
        "idx": 9,
        "group": "B",
        "page_name": "Skooldio",
        "url": "https://www.facebook.com/skooldio",
        "search_query": "Skooldio",
    },
    {
        "idx": 10,
        "group": "B",
        "page_name": "BrandThink",
        "url": "https://www.facebook.com/brandthink.me",
        "search_query": "BrandThink",
    },
]

MUTE_JS = """
(() => {
  const mute = el => { try { el.muted = true; el.volume = 0; } catch (_) {} };
  const all = () => document.querySelectorAll('video,audio');
  all().forEach(mute);
  if (!window.__mxMutedHooked) {
    window.__mxMutedHooked = true;
    document.addEventListener('play', e => mute(e.target), true);
    new MutationObserver(() => all().forEach(mute))
      .observe(document.documentElement, { childList: true, subtree: true });
  }
})();
"""

BLOCK_CHECK_JS = """
(() => {
  const url = location.href || '';
  const body = (document.body && document.body.innerText || '').slice(0, 4000);
  const urlBad = /\\/(login|checkpoint|recover|two_step_verification|two_factor|security_check)/i.test(url);
  const pwInput = !!document.querySelector('input[type="password"], input[name="pass"]');
  const captchaRe = /(captcha|recaptcha|hcaptcha|turnstile|security check|confirm your identity|ยืนยันตัวตน|ตรวจสอบความปลอดภัย|ป้อนอักขระ|คุณไม่ใช่โปรแกรมอัตโนมัติ)/i;
  const loginWallRe = /(log in to continue|sign up for facebook|เข้าสู่ระบบเพื่อดำเนินการต่อ|สร้างบัญชีใหม่เพื่อดู)/i;
  const mCap = body.match(captchaRe);
  const mLog = body.match(loginWallRe);
  return {
    url: url.split('?')[0],
    title: (document.title || '').slice(0, 120),
    blocked: urlBad || pwInput || Boolean(mCap) || (Boolean(mLog) && document.querySelectorAll('[role="article"]').length === 0),
    reason: urlBad ? 'url_auth_or_checkpoint'
          : pwInput ? 'password_input_detected'
          : mCap ? ('captcha_or_check:' + mCap[0])
          : (mLog && document.querySelectorAll('[role="article"]').length === 0) ? ('login_wall:' + mLog[0])
          : '',
    article_count: document.querySelectorAll('[role="article"]').length,
  };
})();
"""

FOLLOWERS_JS = """
(() => {
  const header = (document.querySelector('[role="main"]') || document.body).innerText || '';
  const lines = header.split(/\\n+/).map(s => s.trim()).filter(Boolean).slice(0, 80);
  const matches = [];
  for (const line of lines) {
    if (/(ผู้ติดตาม|followers?|คนติดตาม|ถูกใจ.*คน|likes?)/i.test(line) && /\\d/.test(line) && line.length < 120) {
      matches.push(line);
    }
  }
  return {
    h1: (document.querySelector('h1') && document.querySelector('h1').innerText || '').trim().slice(0, 120),
    follower_lines: matches.slice(0, 6),
  };
})();
"""

SEARCH_TOP_PAGE_JS = """
(() => {
  const links = [...document.querySelectorAll('a[href*="facebook.com/"]')];
  const out = [];
  const seen = new Set();
  for (const a of links) {
    const href = a.href || '';
    if (/\\/(search|hashtag|groups|watch|reel|reels|events|marketplace|gaming|friends|notifications|messages|bookmarks|settings|login|checkpoint|help|policies)\\b/i.test(href)) continue;
    const clean = href.split('&__')[0].split('?__')[0];
    if (clean === 'https://www.facebook.com/' || clean === 'https://www.facebook.com') continue;
    const text = (a.innerText || '').replace(/\\s+/g, ' ').trim();
    if (!text || text.length < 2 || text.length > 100) continue;
    if (seen.has(clean)) continue;
    seen.add(clean);
    out.push({ href: clean, text });
    if (out.length >= 12) break;
  }
  return out;
})();
"""

# Read-only DOM extraction of visible Facebook feed articles.
EXTRACT_POSTS_JS = """
(() => {
  const articles = [...document.querySelectorAll('[role="article"]')];
  // Exclude comment sub-articles nested inside post articles.
  const topArticles = articles.filter(el => {
    let p = el.parentElement;
    while (p) {
      if (p.getAttribute && p.getAttribute('role') === 'article') return false;
      p = p.parentElement;
    }
    return true;
  });

  const cleanText = s => (s || '').replace(/\\u00a0/g, ' ').replace(/[ \\t]+/g, ' ').trim();

  const results = [];
  for (const art of topArticles) {
    const ariaLabel = art.getAttribute('aria-label') || '';
    if (/^(comment|ความคิดเห็น|reply|การตอบกลับ)/i.test(ariaLabel)) continue;

    // Raw text of the post card (capped) for fallback parsing.
    const rawText = (art.innerText || '').slice(0, 6000);
    if (rawText.length < 25) continue;

    // Post permalink (skip hashtag, profile, photo-only noise when possible).
    let postUrl = '';
    let postDateRaw = '';
    const timeLinks = [...art.querySelectorAll('a[href]')];
    for (const a of timeLinks) {
      const h = a.href || '';
      const t = cleanText(a.innerText || a.getAttribute('aria-label') || '');
      if (/\\/(posts|permalink|videos|reel|watch|photo|story\\.php|permalink\\.php)/i.test(h)) {
        if (!postUrl && !/comment_id=/i.test(h)) postUrl = h;
        if (!postDateRaw && t && t.length <= 60 && !/^(like|comment|share|ถูกใจ|แสดงความคิดเห็น|แชร์)$/i.test(t)) {
          if (/(\\d+\\s*(นาที|ชม\\.|ชั่วโมง|วัน|สัปดาห์|เดือน|ปี|m|h|d|w|y|min|hr|hrs|day|wk)|ม\\.ค\\.|ก\\.พ\\.|มี\\.ค\\.|เม\\.ย\\.|พ\\.ค\\.|มิ\\.ย\\.|ก\\.ค\\.|ส\\.ค\\.|ก\\.ย\\.|ต\\.ค\\.|พ\\.ย\\.|ธ\\.ค\\.|Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec|เมื่อวาน|Yesterday|Just now|เมื่อสักครู่)/i.test(t)) {
            postDateRaw = t;
          }
        }
      }
    }
    if (!postDateRaw) {
      const abbr = art.querySelector('abbr, [data-utime]');
      if (abbr) postDateRaw = cleanText(abbr.innerText || abbr.getAttribute('title') || abbr.getAttribute('aria-label') || '');
    }

    // Main caption/message container.
    const msgNodes = [...art.querySelectorAll('[data-ad-preview="message"], [data-ad-comet-preview="message"]')];
    let caption = '';
    let hasTruncated = false;
    if (msgNodes.length > 0) {
      caption = msgNodes.map(n => n.innerText || '').join('\\n').trim();
    } else {
      // Fallback: pick largest dir="auto" block outside comments/toolbars.
      const dirNodes = [...art.querySelectorAll('div[dir="auto"]')].filter(d => {
        if (d.closest('[role="article"]') !== art) return false;
        if (d.closest('form')) return false;
        return cleanText(d.innerText).length > 10;
      });
      if (dirNodes.length > 0) {
        caption = dirNodes.sort((a, b) => (b.innerText || '').length - (a.innerText || '').length)[0].innerText.trim();
      }
    }
    if (/(ดูเพิ่มเติม|See more)\\s*$/i.test(caption) || /(ดูเพิ่มเติม|See more)/.test(rawText.slice(0, 1200))) {
      hasTruncated = true;
    }

    // Strip trailing "ดูเพิ่มเติม"/"See more" token from hook/caption measurement note.
    const captionCleaned = caption.replace(/\\s*(…|\\.{3})?\\s*(ดูเพิ่มเติม|See more)\\s*$/i, '').trim();
    const lines = captionCleaned.split(/\\n+/).map(l => l.trim()).filter(Boolean);
    const hookLine1 = lines[0] || '';

    // Media & format detection.
    const videos = [...art.querySelectorAll('video')];
    const hasVideo = videos.length > 0;
    const isReelLink = timeLinks.some(a => /\\/reel\\//i.test(a.href || ''));
    const isLive = /(ถ่ายทอดสด|LIVE\\b|was live|กำลังถ่ายทอดสด)/i.test(rawText.slice(0, 300));
    const hasPoll = Boolean(art.querySelector('input[type="radio"], input[type="checkbox"]')) && /(โหวต|poll|vote)/i.test(rawText);

    // Filter out tiny avatars/emojis/icons when counting photos.
    const imgs = [...art.querySelectorAll('img')].filter(img => {
      const r = img.getBoundingClientRect();
      const src = img.currentSrc || img.src || '';
      if (/emoji\\.php|static\\.xx\\.fbcdn\\.net\\/images\\/emoji/i.test(src)) return false;
      if (r.width >= 150 && r.height >= 120) return true;
      return false;
    });
    const photoLinks = new Set(
      timeLinks
        .map(a => a.href || '')
        .filter(h => /\\/photo(\\.php|\\/|\\?)/i.test(h) || /set=pcb\\./i.test(h))
        .map(h => h.split('&__')[0])
    );
    const plusMoreMatch = rawText.match(/\\+(\\d{1,3})\\s*$/m);
    const extraPhotos = plusMoreMatch ? parseInt(plusMoreMatch[1], 10) : 0;
    const photoCount = Math.max(imgs.length, photoLinks.size) + extraPhotos;

    // External links inside caption or link preview cards.
    const hasLinkInCaption = /https?:\\/\\/\\S+|www\\.\\S+|\\b(?:bit\\.ly|lin\\.ee|linktr\\.ee|line\\.me|youtu\\.be|youtube\\.com|t\\.me|shorturl\\.at)\\/\\S*/i.test(captionCleaned);
    const hasExternalCard = timeLinks.some(a => {
      const h = a.href || '';
      return /l\\.facebook\\.com\\/l\\.php/i.test(h) || (/^https?:\\/\\//i.test(h) && !/facebook\\.com|fb\\.com|fbcdn\\.net/i.test(h));
    });

    // Colored text card heuristic: short caption, no media/video/external card, non-neutral bg box.
    let isColoredCard = false;
    if (!hasVideo && photoCount === 0 && !hasExternalCard && captionCleaned.length > 0 && captionCleaned.length <= 220) {
      const coloredBox = [...art.querySelectorAll('div')].find(d => {
        const st = getComputedStyle(d);
        const r = d.getBoundingClientRect();
        if (r.width < 250 || r.height < 180) return false;
        const hasBgImg = st.backgroundImage && st.backgroundImage !== 'none';
        const bg = st.backgroundColor || '';
        const nonNeutralBg = bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'rgb(255, 255, 255)' && bg !== 'rgb(36, 37, 38)' && bg !== 'rgb(24, 25, 26)';
        return (hasBgImg || nonNeutralBg) && cleanText(d.innerText).length > 0 && cleanText(d.innerText).length <= 240;
      });
      if (coloredBox) isColoredCard = true;
    }

    // Check first visible comment inside the post card for links (read-only).
    const nestedComments = [...art.querySelectorAll('[role="article"]')].slice(0, 3);
    const firstCommentText = nestedComments.map(c => c.innerText || '').join(' ');
    const hasLinkInFirstComment = nestedComments.length > 0
      ? /https?:\\/\\/\\S+|www\\.\\S+|\\b(?:bit\\.ly|lin\\.ee|linktr\\.ee|line\\.me|youtu\\.be|youtube\\.com|t\\.me)\\/\\S*/i.test(firstCommentText)
      : null;

    // Video duration text if present (distinguishes reel_short_video vs long_video).
    let videoDurationRaw = '';
    if (hasVideo || isReelLink) {
      const durMatch = rawText.match(/\\b(\\d{1,2}:\\d{2}(?::\\d{2})?)\\b/);
      if (durMatch) videoDurationRaw = durMatch[1];
    }

    // Engagement metrics extraction from aria-labels and metric strip.
    const metricLabels = [...art.querySelectorAll('[aria-label]')].map(e => e.getAttribute('aria-label') || '');
    const reactionCandidates = metricLabels.filter(l => /(ถูกใจ|ความรู้สึก|reactions?|like|love|haha|wow|sad|angry|care|All reactions|รู้สึก)/i.test(l) && /\\d/.test(l));
    const toolbarText = [...art.querySelectorAll('span, a, div[role="button"]')]
      .map(e => cleanText(e.innerText || ''))
      .filter(t => t && t.length <= 45 && /\\d/.test(t) && /(ความคิดเห็น|แชร์|comments?|shares?|ถูกใจ|คน|พัน|หมื่น|แสน|ล้าน|K|M)/i.test(t));

    // Inspect sibling/text just above action buttons for bare reaction number.
    const bareReactionCandidates = [];
    const rxBtn = art.querySelector('[aria-label*="All reactions"], [aria-label*="ความรู้สึกทั้งหมด"], [aria-label*="ถูกใจ"], span.xrbpyxo, span.x1e558r4');
    if (rxBtn) {
      const txt = cleanText(rxBtn.innerText || rxBtn.getAttribute('aria-label') || '');
      if (txt && /\\d/.test(txt)) bareReactionCandidates.push(txt);
    }

    results.push({
      post_url: postUrl,
      post_date_raw: postDateRaw,
      caption: captionCleaned.slice(0, 2000),
      caption_len_chars: captionCleaned.length,
      caption_truncated_in_feed: hasTruncated,
      hook_line_1: hookLine1.slice(0, 300),
      photo_count: photoCount,
      has_video: hasVideo,
      is_reel_link: isReelLink,
      is_live: isLive,
      has_poll: hasPoll,
      is_colored_card: isColoredCard,
      has_link_in_caption: hasLinkInCaption,
      has_external_card: hasExternalCard,
      has_link_in_first_comment: hasLinkInFirstComment,
      video_duration_raw: videoDurationRaw,
      reaction_labels: reactionCandidates.slice(0, 8),
      bare_reactions: bareReactionCandidates.slice(0, 5),
      toolbar_metrics: [...new Set(toolbarText)].slice(0, 15),
    });
  }
  return results;
})();
"""


def redact(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", text or "")


def sanitize_url(url: str) -> str:
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        kept = [
            (k, v)
            for k, v in parse_qsl(parts.query, keep_blank_values=False)
            if k.lower() in {"id", "story_fbid", "fbid", "set", "v"}
        ]
        return redact(urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), "")))
    except Exception:
        return redact(url.split("?")[0])


def parse_thai_or_en_number(raw: str) -> int | None:
    if not raw:
        return None
    s = raw.replace(",", "").replace("\u00a0", " ").strip()
    m = re.search(r"(\d+(?:\.\d+)?)\s*(ล้าน|แสน|หมื่น|พัน|B|M|K|m|k|b)?", s)
    if not m:
        return None
    val = float(m.group(1))
    unit = (m.group(2) or "").lower()
    mult = {
        "": 1,
        "พัน": 1_000,
        "k": 1_000,
        "หมื่น": 10_000,
        "แสน": 100_000,
        "ล้าน": 1_000_000,
        "m": 1_000_000,
        "b": 1_000_000_000,
    }.get(unit, 1)
    return int(round(val * mult))


def parse_followers(lines: list[str]) -> tuple[int | None, str]:
    for line in lines:
        if re.search(r"(ผู้ติดตาม|followers?|คนติดตาม)", line, re.I):
            n = parse_thai_or_en_number(line)
            if n is not None and n >= 10:
                return n, line
    for line in lines:
        n = parse_thai_or_en_number(line)
        if n is not None and n >= 10:
            return n, line
    return None, (lines[0] if lines else "")


def parse_metrics(item: dict[str, Any]) -> tuple[int | None, int | None, int | None]:
    reactions: int | None = None
    comments: int | None = None
    shares: int | None = None

    for lbl in item.get("reaction_labels", []) + item.get("bare_reactions", []):
        if re.search(r"(All reactions|ความรู้สึกทั้งหมด|ถูกใจ|reactions?|คน)", lbl, re.I):
            n = parse_thai_or_en_number(lbl)
            if n is not None:
                reactions = max(reactions or 0, n)

    if reactions is None:
        for bare in item.get("bare_reactions", []):
            if re.fullmatch(r"\s*\d[\d.,]*\s*(?:ล้าน|แสน|หมื่น|พัน|[KkMmBb])?\s*", bare):
                n = parse_thai_or_en_number(bare)
                if n is not None:
                    reactions = n
                    break

    for t in item.get("toolbar_metrics", []):
        if re.search(r"(ความคิดเห็น|comments?)", t, re.I):
            n = parse_thai_or_en_number(t)
            if n is not None:
                comments = max(comments or 0, n)
        elif re.search(r"(แชร์|shares?)", t, re.I):
            n = parse_thai_or_en_number(t)
            if n is not None:
                shares = max(shares or 0, n)
        elif reactions is None and re.search(r"(ถูกใจ|คน)", t, re.I):
            n = parse_thai_or_en_number(t)
            if n is not None:
                reactions = n

    return reactions, comments, shares


def parse_duration_seconds(raw: str) -> int | None:
    if not raw:
        return None
    parts = [int(p) for p in raw.split(":") if p.isdigit()]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return None


def classify_format(item: dict[str, Any]) -> str:
    if item.get("is_live"):
        return "live"
    if item.get("has_poll"):
        return "poll"
    if item.get("is_reel_link"):
        return "reel_short_video"
    if item.get("has_video"):
        dur = parse_duration_seconds(item.get("video_duration_raw", ""))
        if dur is not None and dur <= 95:
            return "reel_short_video"
        return "long_video"
    if item.get("has_external_card") or (item.get("has_link_in_caption") and item.get("photo_count", 0) == 0):
        return "link_post"
    pc = int(item.get("photo_count") or 0)
    if pc >= 2:
        return "multi_photo_album"
    if pc == 1:
        return "single_photo"
    if item.get("is_colored_card"):
        return "text_colored_card"
    return "text_plain"


def detect_cta_type(caption: str) -> str:
    c = (caption or "").lower()
    if not c:
        return "none"
    if re.search(r"(คอมเมนต์|comment|พิมพ์\s*[\"']?|แสดงความคิดเห็น|เล่ามา|แชร์ประสบการณ์|คิดว่าไง|เห็นด้วยไหม|เลือกข้อไหน)", c):
        return "comment_prompt"
    if re.search(r"(แชร์เก็บ|กดแชร์|share|ส่งต่อให้เพื่อน|แท็กเพื่อน|tag\s)", c):
        return "share_or_tag"
    if re.search(r"(กดเซฟ|บันทึกไว้|save\s|เก็บไว้ดู|เก็บไว้อ่าน)", c):
        return "save"
    if re.search(r"(กดติดตาม|ติดตาม|follow|subscribe|สั่นกระดิ่ง|เปิดแจ้งเตือน)", c):
        return "follow"
    if re.search(r"(ทักแชท|ทักไลน์|แอดไลน์|line\s*@|inbox|dm\b|สมัคร|ลงทะเบียน|คลิกลิงก์|กดลิงก์|อ่านต่อที่|ดูเพิ่มเติมที่|รายละเอียดที่)", c):
        return "link_or_dm"
    if "?" in caption or "ไหม" in c or "มั้ย" in c or "ยังไง" in c:
        return "question"
    return "none"


def wait_and_mute(page: Page, wait_ms: int = 2500) -> None:
    try:
        page.evaluate(MUTE_JS)
    except Exception:
        pass
    page.wait_for_timeout(wait_ms)
    try:
        page.evaluate(MUTE_JS)
    except Exception:
        pass


def check_block(page: Page) -> dict[str, Any]:
    try:
        return page.evaluate(BLOCK_CHECK_JS)
    except Exception as e:
        return {"blocked": True, "reason": f"eval_error:{type(e).__name__}", "url": sanitize_url(page.url)}


def resolve_page_url(page: Page, target: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    if target.get("url"):
        return target["url"], None
    q = quote(target["search_query"])
    search_url = f"https://www.facebook.com/search/pages/?q={q}"
    page.goto(search_url, wait_until="domcontentloaded", timeout=30000)
    wait_and_mute(page, 3500)
    blk = check_block(page)
    if blk.get("blocked"):
        return None, blk
    candidates = page.evaluate(SEARCH_TOP_PAGE_JS)
    if not candidates:
        return None, {"blocked": False, "reason": "search_no_candidates"}
    q_tokens = [t.lower() for t in re.split(r"[\s:]+", target["page_name"]) if len(t) >= 2]
    best = None
    best_score = -1
    for c in candidates:
        txt = (c.get("text") or "").lower()
        score = sum(1 for tok in q_tokens if tok in txt)
        if score > best_score:
            best_score = score
            best = c
    if best and best.get("href"):
        return sanitize_url(best["href"]), None
    return sanitize_url(candidates[0]["href"]), None


def harvest_one_page(
    page: Page,
    target: dict[str, Any],
    *,
    target_posts: int,
    max_scrolls: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    t0 = time.time()
    page_meta: dict[str, Any] = {
        "idx": target["idx"],
        "group": target["group"],
        "page_name": target["page_name"],
        "resolved_url": "",
        "followers_approx": None,
        "followers_raw": "",
        "posts_collected": 0,
        "status": "pending",
        "reason": "",
    }

    url, err = resolve_page_url(page, target)
    if not url:
        page_meta["status"] = "blocked" if (err and err.get("blocked")) else "not_found"
        page_meta["reason"] = (err or {}).get("reason", "no_url")
        return [], page_meta

    page_meta["resolved_url"] = sanitize_url(url)
    page.goto(url, wait_until="domcontentloaded", timeout=30000)
    wait_and_mute(page, 4000)

    blk = check_block(page)
    if blk.get("blocked"):
        page_meta["status"] = "blocked"
        page_meta["reason"] = blk.get("reason", "blocked_after_goto")
        return [], page_meta

    f_info = page.evaluate(FOLLOWERS_JS)
    followers_num, followers_raw = parse_followers(f_info.get("follower_lines", []))
    page_meta["followers_approx"] = followers_num
    page_meta["followers_raw"] = redact(followers_raw)
    page_meta["dom_h1"] = redact(f_info.get("h1", ""))

    # Scroll gently to collect target_posts unique posts. Read-only: zero clicks.
    seen_keys: set[str] = set()
    collected: list[dict[str, Any]] = []
    stagnant = 0

    for _ in range(max_scrolls + 1):
        blk = check_block(page)
        if blk.get("blocked"):
            page_meta["status"] = "blocked_mid_scroll"
            page_meta["reason"] = blk.get("reason", "")
            break

        batch = page.evaluate(EXTRACT_POSTS_JS)
        before = len(collected)
        for item in batch:
            clean_post_url = sanitize_url(item.get("post_url", ""))
            key = clean_post_url or f"{item.get('post_date_raw','')}|{item.get('hook_line_1','')[:80]}"
            if not key or key in seen_keys:
                continue
            seen_keys.add(key)

            reactions, comments, shares = parse_metrics(item)
            fmt = classify_format(item)
            caption = redact(item.get("caption", ""))
            hook_1 = redact(item.get("hook_line_1", ""))

            c_to_r = round(comments / reactions, 4) if (reactions and reactions > 0 and comments is not None) else None
            s_to_r = round(shares / reactions, 4) if (reactions and reactions > 0 and shares is not None) else None
            total_eng = (reactions or 0) + (comments or 0) + (shares or 0)
            eng_per_1k = (
                round((total_eng / followers_num) * 1000, 3)
                if (followers_num and followers_num > 0 and (reactions is not None or comments is not None or shares is not None))
                else None
            )

            collected.append({
                "page_idx": target["idx"],
                "group": target["group"],
                "page_name": target["page_name"],
                "page_url": page_meta["resolved_url"],
                "followers_approx": followers_num,
                "post_url": clean_post_url,
                "post_date_raw": redact(item.get("post_date_raw", "")),
                "format_type": fmt,
                "photo_count": int(item.get("photo_count") or 0),
                "has_link_in_caption": bool(item.get("has_link_in_caption") or item.get("has_external_card")),
                "has_link_in_first_comment": item.get("has_link_in_first_comment"),
                "hook_line_1": hook_1,
                "caption_len_chars": int(item.get("caption_len_chars") or 0),
                "caption_truncated_in_feed": bool(item.get("caption_truncated_in_feed")),
                "cta_type": detect_cta_type(caption),
                "reactions": reactions,
                "comments": comments,
                "shares": shares,
                "comment_to_reaction_ratio": c_to_r,
                "share_to_reaction_ratio": s_to_r,
                "engagement_per_1k_followers": eng_per_1k,
                "video_duration_raw": item.get("video_duration_raw", ""),
                "caption_excerpt": caption[:400],
                "harvested_at": datetime.now(TH_TZ).isoformat(timespec="seconds"),
            })
            if len(collected) >= target_posts:
                break

        if len(collected) >= target_posts:
            break

        if len(collected) == before:
            stagnant += 1
        else:
            stagnant = 0
        if stagnant >= 4:
            break

        page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 1.4));")
        wait_and_mute(page, random.randint(2000, 4000))

    page_meta["posts_collected"] = len(collected)
    page_meta["elapsed_s"] = round(time.time() - t0, 1)
    if not page_meta["status"].startswith("blocked"):
        page_meta["status"] = "ok" if collected else "empty"
    return collected, page_meta


def main() -> int:
    ap = argparse.ArgumentParser(description="Read-only Facebook Page engagement harvester over CDP")
    ap.add_argument("--cdp-url", default=DEFAULT_CDP_URL)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--target-posts", type=int, default=15)
    ap.add_argument("--max-scrolls", type=int, default=18)
    ap.add_argument("--pages", default="", help="Comma-separated page indices (1..10), default all")
    args = ap.parse_args()

    parsed_cdp = urlsplit(args.cdp_url)
    if parsed_cdp.scheme != "http" or parsed_cdp.hostname not in {"127.0.0.1", "localhost"}:
        print(f"REFUSED: --cdp-url must be local loopback http://127.0.0.1:<port>, got {args.cdp_url!r}", file=sys.stderr)
        return 2

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = out_dir / "posts_raw.jsonl"
    meta_path = out_dir / "harvest_meta.json"

    wanted = None
    if args.pages.strip():
        wanted = {int(x.strip()) for x in args.pages.split(",") if x.strip().isdigit()}
    targets = [t for t in TARGETS if wanted is None or t["idx"] in wanted]

    all_posts: list[dict[str, Any]] = []
    meta_rows: list[dict[str, Any]] = []
    aborted_reason = ""

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(args.cdp_url)
        ctx = browser.contexts[0] if browser.contexts else browser.new_context()
        page = ctx.new_page()
        try:
            page.set_viewport_size({"width": 1280, "height": 900})
            for target in targets:
                try:
                    posts, meta = harvest_one_page(
                        page,
                        target,
                        target_posts=args.target_posts,
                        max_scrolls=args.max_scrolls,
                    )
                except PWTimeout as e:
                    posts = []
                    meta = {
                        "idx": target["idx"],
                        "group": target["group"],
                        "page_name": target["page_name"],
                        "status": "timeout",
                        "reason": f"timeout:{str(e)[:80]}",
                        "posts_collected": 0,
                    }
                except Exception as e:
                    posts = []
                    meta = {
                        "idx": target["idx"],
                        "group": target["group"],
                        "page_name": target["page_name"],
                        "status": "error",
                        "reason": redact(f"{type(e).__name__}:{str(e)[:120]}"),
                        "posts_collected": 0,
                    }
                all_posts.extend(posts)
                meta_rows.append(meta)
                print(
                    f"[{meta['idx']:02d}/10 G{meta['group']}] {meta['page_name']}: "
                    f"status={meta['status']} posts={meta['posts_collected']} "
                    f"followers={meta.get('followers_approx')} reason={meta.get('reason','')}",
                    flush=True,
                )
                # HARD STOP on login/checkpoint/CAPTCHA — never push through.
                if str(meta.get("status", "")).startswith("blocked"):
                    aborted_reason = f"stopped_at_page_{meta['idx']}:{meta.get('reason','')}"
                    print(f"ABORT: {aborted_reason}", flush=True)
                    break
        finally:
            try:
                page.close()
            except Exception:
                pass

    with jsonl_path.open("w", encoding="utf-8") as fh:
        for row in all_posts:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    summary = {
        "brief": "O-20261230-2300-5ebb",
        "cdp_url": args.cdp_url,
        "read_only": True,
        "screenshots_taken": 0,
        "aborted_reason": aborted_reason,
        "total_posts": len(all_posts),
        "pages": meta_rows,
        "finished_at": datetime.now(TH_TZ).isoformat(timespec="seconds"),
    }
    meta_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"DONE total_posts={len(all_posts)} out={jsonl_path}")
    return 3 if aborted_reason else 0


if __name__ == "__main__":
    sys.exit(main())
