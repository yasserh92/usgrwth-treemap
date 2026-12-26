#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""USGRWTH Treemap updater.

Sole permitted data sources: Lunate USGRWTH holdings page for portfolio
weights, and TradingView ADX:USGRWTH ALL-time chart for fund-price history.
If either source cannot be read or validated, its existing local cache is
retained and the failure is recorded; no third-party fallback is permitted.
"""
from __future__ import annotations
import asyncio, json, math, re, sys, traceback, colorsys, argparse, time, subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / 'data.json'
LOG_FILE = ROOT / 'update_log.json'
LUNATE_URL = 'https://etfs.lunate.com/en/etf-detail/USGRWTH?section=holdings'
TRADINGVIEW_COMPONENTS = 'https://www.tradingview.com/symbols/SPX/components/'
TRADINGVIEW_HISTORY = 'https://www.tradingview.com/symbols/ADX-USGRWTH/?timeframe=ALL'

ALIASES = {
 'AAPL': ['Apple'], 'NVDA': ['Nvidia'], 'MSFT': ['Microsoft'], 'AMZN': ['Amazon.com', 'Amazon'],
 'AVGO': ['Broadcom'], 'GOOGL': ['Alphabet Class A', 'Alphabet Inc Class A', 'Alphabet Inc. Class A'],
 'META': ['Meta Platforms', 'Meta'], 'GOOG': ['Alphabet Class C', 'Alphabet Inc Class C', 'Alphabet Inc. Class C'],
 'TSLA': ['Tesla'], 'LLY': ['Eli Lilly'], 'MU': ['Micron Technology', 'Micron'],
 'AMD': ['Advanced Micro Devices'], 'V': ['Visa'], 'XOM': ['ExxonMobil Holdings', 'ExxonMobil', 'Exxon Mobil'],
 'JNJ': ['Johnson & Johnson'], 'MA': ['Mastercard'], 'CSCO': ['Cisco Systems', 'Cisco'], 'ABBV': ['AbbVie'],
 'PLTR': ['Palantir Technologies', 'Palantir'], 'PG': ['Procter & Gamble'], 'CVX': ['Chevron'],
 'KO': ['Coca-Cola'], 'MRK': ['Merck & Co', 'Merck'], 'HD': ['Home Depot'], 'UNH': ['UnitedHealth Group'],
 'INTC': ['Intel'], 'RTX': ['RTX'], 'AMAT': ['Applied Materials'], 'LRCX': ['Lam Research'], 'ORCL': ['Oracle'],
 'CASH': ['Cash and Accruals', 'CASH']
}

MONTHS = {m.lower(): i for i,m in enumerate(['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'],1)}
UPDATE_INTERVAL_HOURS = 6


def parse_iso_utc(value):
    if not value: return None
    try:
        return datetime.fromisoformat(str(value).replace('Z','+00:00')).astimezone(timezone.utc)
    except Exception:
        return None


def update_is_fresh(data, hours=UPDATE_INTERVAL_HOURS):
    # Throttle repeated attempts, including unsuccessful ones, while serving the cache.
    previous={}
    try:
        previous=json.loads(LOG_FILE.read_text(encoding='utf-8'))
    except Exception: pass
    stamp=parse_iso_utc(previous.get('finished_at') or previous.get('attempted_at'))
    if stamp is None:
        stamp=parse_iso_utc((data.get('meta') or {}).get('last_attempt_at'))
    if stamp is None: return False, None
    age=(datetime.now(timezone.utc)-stamp).total_seconds()/3600
    return age < hours, max(0.0,age)



def logo_file_valid(holding):
    rel=holding.get('logo')
    if not rel: return False
    path=ROOT/rel
    try: return path.is_file() and path.stat().st_size>100
    except Exception: return False




def rebuild_adaptive_logos(holdings):
    """Create display-only logo assets; never add decorative strokes."""
    try:
        from logo_contrast import rebuild_adaptive_logos as _rebuild
        made=_rebuild(ROOT,holdings)
        print(f'[INFO] Adaptive logo assets ready: {made}/30')
    except Exception as exc:
        print(f'[WARN] Adaptive logo generation failed; existing assets preserved: {exc}')


def now_iso(): return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00','Z')
def num(v):
    try:
        if isinstance(v,str): v=v.replace(',','').replace('%','').strip()
        x=float(v)
        return x if math.isfinite(x) else None
    except Exception: return None

def load_data():
    if not DATA_FILE.exists(): raise FileNotFoundError('data.json is missing')
    return json.loads(DATA_FILE.read_text(encoding='utf-8'))

def save_json_atomic(path: Path, payload):
    tmp=path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
    tmp.replace(path)

def parse_date_any(s):
    s=(s or '').strip()
    if not s: return None
    for fmt in ('%Y-%m-%d','%b %d, %Y','%b %d %Y','%d %b %Y','%B %d, %Y','%d %B %Y'):
        try: return datetime.strptime(s,fmt).strftime('%Y-%m-%d')
        except ValueError: pass
    return None

def find_weight(text, aliases):
    """Find an adjacent percent in a textual company row (either name-first or percent-first)."""
    line=re.sub(r'\s+',' ',str(text or '')).strip()
    for alias in aliases:
        # name ... weight, commonly found in visible text rows
        pat=re.compile(re.escape(alias)+r'[^\d%]{0,100}(\d{1,2}(?:\.\d{1,4})?)\s*%',re.I)
        m=pat.search(line)
        if m:
            val=num(m.group(1))
            if val is not None and 0 < val <= 50: return val
        # percent ... name, as sometimes returned by charts/accessibility labels
        pat=re.compile(r'(\d{1,2}(?:\.\d{1,4})?)\s*%[^\w]{0,32}'+re.escape(alias),re.I)
        m=pat.search(line)
        if m:
            val=num(m.group(1))
            if val is not None and 0 < val <= 50: return val
    return None

def match_ticker_from_name(text):
    """Resolve known fund constituent names without relying on table column order."""
    raw=str(text or '')
    upper=raw.upper()
    # Distinguish Alphabet share classes before generic Alphabet matching.
    if 'ALPHABET' in upper or 'GOOGLE' in upper:
        if re.search(r'(CLASS|CLS|SHARES?)\s*(C|2)\b|\bGOOG\b',upper): return 'GOOG'
        if re.search(r'(CLASS|CLS|SHARES?)\s*(A|1)\b|\bGOOGL\b',upper): return 'GOOGL'
    norm=normalize_name(raw)
    for tk, aliases in ALIASES.items():
        if tk=='CASH':
            if 'cashandaccrual' in norm or re.search(r'\bCASH\b',upper): return 'CASH'
            continue
        for alias in aliases:
            an=normalize_name(alias)
            if an and an in norm: return tk
    # Exact ticker token
    tokens=set(re.findall(r'\b[A-Z]{1,6}\b',upper))
    for tk in ALIASES:
        if tk in tokens: return tk
    return None

def parse_lunate_text(text):
    """Extract one percentage per known holding without flattening row boundaries.

    The Lunate page often renders a holding name and its percentage as separate
    DOM text nodes. This parser therefore locates each constituent name and
    reads the first percentage before the next constituent name.
    """
    raw=str(text or '')
    flat=re.sub(r'\s+',' ',raw)
    marker=re.search(r'Fund\s+Top\s+Holdings',flat,re.I)
    if marker:
        # Use the same offset against the original source as much as possible.
        raw_start=marker.start()
        # Re-find heading in raw text to preserve line breaks.
        raw_marker=re.search(r'Fund\s+Top\s+Holdings',raw,re.I)
        segment=raw[raw_marker.end():] if raw_marker else raw
    else:
        segment=raw
    stop=re.search(r'(?:Maturity\s+Breakdown|Credit\s+Ratings|Top\s+Issuers|Dividend\s+Purification)',segment,re.I)
    if stop: segment=segment[:stop.start()]

    # Collect all known company-name mentions. Prefer the longest alias when
    # two names overlap (for example, Amazon vs Amazon.com).
    mentions=[]
    alias_patterns=[]
    for ticker,aliases in ALIASES.items():
        for alias in aliases:
            alias_patterns.append((ticker,alias))
    alias_patterns.sort(key=lambda x:len(x[1]),reverse=True)
    for ticker,alias in alias_patterns:
        # Treat punctuation and typographic dashes as interchangeable separators.
        words=re.findall(r'[A-Za-z0-9]+',alias)
        if not words: continue
        pattern=r'(?<![A-Za-z0-9])'+r'[^A-Za-z0-9]*'.join(re.escape(w) for w in words)+r'(?![A-Za-z0-9])'
        for match in re.finditer(pattern,segment,re.I):
            mentions.append((match.start(),match.end(),ticker,alias))
    mentions.sort(key=lambda x:(x[0],-(x[1]-x[0])))
    unique=[]
    for item in mentions:
        if unique and item[0] < unique[-1][1]:
            # A longer alias at the same start wins; same-ticker overlap is ignored.
            if item[0]==unique[-1][0] and item[1]>unique[-1][1]:
                unique[-1]=item
            continue
        unique.append(item)

    found={}
    for i,(pos,end,ticker,alias) in enumerate(unique):
        next_pos=unique[i+1][0] if i+1<len(unique) else len(segment)
        # Standard Lunate rows put the company first and its weight afterwards.
        tail=segment[end:min(next_pos,end+180)]
        vals=re.findall(r'(?<![\d.])(\d{1,2}(?:\.\d{1,4})?)\s*%',tail)
        weight=num(vals[0]) if vals else None
        if weight is None:
            # Some responsive layouts put the percentage in the preceding cell.
            prev_pos=unique[i-1][1] if i else max(0,pos-80)
            prior=segment[prev_pos:pos]
            prior_vals=re.findall(r'(?<![\d.])(\d{1,2}(?:\.\d{1,4})?)\s*%',prior)
            if prior_vals: weight=num(prior_vals[-1])
        if weight is not None and 0<weight<=50:
            found[ticker]=round(weight,4)

    # Fallback for layouts where names are presented inside a single text chunk
    # and punctuation breaks the stricter alias boundary matcher.
    if len(found)<5:
        for ticker,aliases in ALIASES.items():
            if ticker in found: continue
            value=find_weight(segment,aliases)
            if value is not None: found[ticker]=value

    # The page has a separate characteristics date (for example, 30 Oct)
    # before the holdings section. Only use the date adjacent to Fund Top Holdings.
    asof=None
    segment_flat=re.sub(r'\s+',' ',segment)
    m=re.search(r'As\s+of\s+(\d{1,2}\s+[A-Za-z]{3,9}\s+20\d{2}|[A-Za-z]{3,9}\s+\d{1,2},?\s+20\d{2})',segment_flat,re.I)
    if m: asof=parse_date_any(m.group(1))
    if not asof:
        all_dates=list(re.finditer(r'As\s+of\s+(\d{1,2}\s+[A-Za-z]{3,9}\s+20\d{2}|[A-Za-z]{3,9}\s+\d{1,2},?\s+20\d{2})',flat,re.I))
        if all_dates: asof=parse_date_any(all_dates[-1].group(1))
    return found,asof

WEIGHT_KEYS=('weight','weighting','percentage','percent','allocation','pctofnav','weightinnav','holdingweight','portfolioweight','weightpercent','allocationpercent')
NAME_KEYS=('name','company','companyname','securityname','holdingname','issuer','description','assetname','security')
TICKER_KEYS=('ticker','symbol','ric','stocksymbol','securityticker','code')

def _weight_from_json_value(key, value):
    if isinstance(value,str) and '%' in value:
        x=num(value)
        return x if x is not None and 0<x<=50 else None
    x=num(value)
    if x is None or not (0<x<=50): return None
    k=re.sub(r'[^a-z]','',str(key).lower())
    if x<=1 and not any(z in k for z in ('percent','percentage','pct')):
        # APIs commonly encode allocation as a fraction (0.153 = 15.3%).
        x*=100
    return x if 0<x<=50 else None


def parse_lunate_json_asof(payloads):
    candidates=[]
    date_keys=('asof','as_of','asofdate','as_of_date','holdingsasof','holdings_as_of','updatedat','lastupdated','effective_date','effectivedate')
    def walk(obj):
        if isinstance(obj,dict):
            for k,v in obj.items():
                kk=re.sub(r'[^a-z]','',str(k).lower())
                if any(re.sub(r'[^a-z]','',x) in kk for x in date_keys) and isinstance(v,str):
                    d=parse_date_any(v[:32])
                    if d:candidates.append(d)
                walk(v)
        elif isinstance(obj,list):
            for x in obj:walk(x)
    for p in payloads:
        try:walk(p)
        except Exception:pass
    return max(candidates) if candidates else None

def not_older_asof(candidate, current):
    if not candidate:return False, 'source did not provide a verifiable holdings as-of date'
    today=datetime.now(timezone.utc).date().isoformat()
    if candidate>today:return False, f'source date {candidate} is in the future'
    if current and candidate<current:return False, f'source date {candidate} is older than saved holdings date {current}'
    return True, None

def parse_lunate_json(payloads):
    """Walk captured Lunate JSON payloads and detect objects with name/ticker + weight fields."""
    found={}
    def walk(obj):
        if isinstance(obj,dict):
            low={str(k).lower():v for k,v in obj.items()}
            ticker=None
            for k in TICKER_KEYS:
                v=low.get(k)
                if isinstance(v,str):
                    vv=v.upper().strip().split(':')[-1]
                    if vv in ALIASES: ticker=vv; break
            joined=' '.join(str(low.get(k,'')) for k in NAME_KEYS)
            if not ticker: ticker=match_ticker_from_name(joined)
            weight=None
            for key,value in obj.items():
                kk=re.sub(r'[^a-z]','',str(key).lower())
                if any(tag in kk for tag in WEIGHT_KEYS):
                    candidate=_weight_from_json_value(key,value)
                    if candidate is not None:
                        weight=candidate
                        # Prefer clearly explicit percentage fields.
                        if 'percent' in kk or 'pct' in kk: break
            if ticker and weight:
                # Resolve collisions conservatively: keep the later candidate only if plausible.
                found[ticker]=round(float(weight),4)
            for value in obj.values(): walk(value)
        elif isinstance(obj,list):
            for item in obj: walk(item)
    for payload in payloads:
        try: walk(payload)
        except Exception: pass
    return found

def parse_lunate_dom_rows(rows):
    found={}
    for row in rows or []:
        pieces=row.get('cells') or []
        txt=' '.join(str(x) for x in pieces)+' '+str(row.get('text') or '')
        tk=match_ticker_from_name(txt)
        if not tk: continue
        # Use the final percent cell in a row (the common Lunate holding layout).
        vals=re.findall(r'(?<![\d.])(\d{1,2}(?:\.\d{1,4})?)\s*%',txt)
        if vals:
            w=num(vals[-1])
            if w and 0<w<=50: found[tk]=w
    return found

def validate_weights(found, source):
    equities=[k for k in found if k!='CASH']
    total=sum(found.values())
    # Do not accept incomplete third-party tables as if they were the official basket.
    expected_count=30
    return len(equities)==expected_count and 97.0<=total<=102.5, len(equities), total

def normalize_name(s): return re.sub(r'[^a-z0-9]+','',str(s or '').lower())

def ticker_from_text(text):
    t=(text or '').upper()
    candidates=[
      ('APPLE','AAPL'),('NVIDIA','NVDA'),('MICROSOFT','MSFT'),('AMAZON','AMZN'),('BROADCOM','AVGO'),
      ('ALPHABET','GOOGL'),('GOOGLE','GOOGL'),('META PLATFORMS','META'),('TESLA','TSLA'),('ELI LILLY','LLY'),
      ('MICRON','MU'),('ADVANCED MICRO','AMD'),('VISA','V'),('EXXON','XOM'),('JOHNSON','JNJ'),('MASTERCARD','MA'),
      ('CISCO','CSCO'),('ABBVIE','ABBV'),('PALANTIR','PLTR'),('PROCTER','PG'),('CHEVRON','CVX'),('COCA-COLA','KO'),
      ('MERCK','MRK'),('HOME DEPOT','HD'),('UNITEDHEALTH','UNH'),('INTEL','INTC'),('RTX','RTX'),
      ('APPLIED MATERIALS','AMAT'),('LAM RESEARCH','LRCX'),('ORACLE','ORCL')]
    for name,tk in candidates:
        if name in t: return tk
    return None

async def goto(page,url,timeout=16000,wait_ms=500):
    try:
        await page.goto(url,wait_until='domcontentloaded',timeout=timeout)
        if wait_ms: await page.wait_for_timeout(wait_ms)
        return True
    except Exception as e:
        print(f'[WARN] Navigation failed: {url} :: {e}')
        return False

async def expand_holdings(page):
    # Lunate may initially show only a short list; expand visible "Show More" controls.
    for _ in range(3):
        try:
            loc=page.get_by_text(re.compile(r'^Show More$',re.I)).first
            if await loc.count():
                await loc.click(timeout=1800)
                await page.wait_for_timeout(500)
            else: break
        except Exception: break

async def _capture_json_response(response, bucket):
    try:
        url=response.url
        ctype=(response.headers or {}).get('content-type','').lower()
        if response.status>=400: return
        if 'json' not in ctype and not any(x in url.lower() for x in ('/api/','graphql','holding','portfolio')): return
        if any(x in url.lower() for x in ('analytics','googletag','segment','telemetry')): return
        payload=await response.json()
        bucket.append({'url':url,'payload':payload})
    except Exception: pass

async def extract_lunate_rows(page):
    # Current Lunate structure: #fundTopHoldings > #HoldingsTopHoldings > li.
    # Later LI elements remain in the DOM with inline display:none. Read
    # textContent, not innerText, so hidden rows are not silently discarded.
    try:
        exact = await page.evaluate(r'''() => {
          const ul = document.querySelector('#fundTopHoldings #HoldingsTopHoldings')
            || document.querySelector('#HoldingsTopHoldings');
          if (!ul) return null;
          return [...ul.children].filter(e => e.tagName === 'LI').map(e => ({
            text: String(e.textContent || '').replace(/\s+/g, ' ').trim(),
            cells: [], source: 'Lunate #HoldingsTopHoldings LI',
            hidden: !(e.offsetWidth || e.offsetHeight || e.getClientRects().length),
            style: e.getAttribute('style') || ''
          }));
        }''')
        if exact is not None:
            return exact
    except Exception: pass
    # Compatibility fallback for older Lunate page layouts.
    try:
        return await page.locator('tr,[role="row"],[data-testid*="holding" i],[class*="holding" i],[class*="Holdings" i]').evaluate_all(            """els => els.map(e => ({text:(e.textContent||e.innerText||'').trim(),cells:[...e.querySelectorAll(':scope > td, :scope > th')].map(x=>(x.textContent||x.innerText||'').trim()),attrs:[...e.attributes].map(a=>[a.name,a.value])})).filter(x=>x.text && x.text.length<500)""")
    except Exception: return []

async def _expand_lunate_sections(page):
    """Expand the actual holdings disclosure; stop as soon as the text stabilizes."""
    clicked=[]
    for _ in range(6):
        before=''
        try: before=await page.locator('body').inner_text(timeout=5000)
        except Exception: pass
        did_click=False
        # Playwright text locator bubbles the click to the real disclosure wrapper.
        try:
            locs=await page.get_by_text(re.compile(r'^Show More$',re.I)).all()
            for loc in locs[:4]:
                try:
                    if await loc.is_visible():
                        await loc.click(timeout=1800,force=True)
                        clicked.append('Show More')
                        did_click=True
                        await page.wait_for_timeout(350)
                except Exception: continue
        except Exception: pass
        # Fallback for controls implemented as a clickable div/span rather than a button.
        if not did_click:
            try:
                result=await page.evaluate(r"""() => {
                  const vis=e=>!!(e.offsetWidth||e.offsetHeight||e.getClientRects().length);
                  const els=[...document.querySelectorAll('body *')].filter(e=>vis(e) &&
                    (e.children.length===0) && /^show more$/i.test((e.innerText||e.textContent||'').trim()));
                  const targets=[];
                  for(const leaf of els){
                    let e=leaf;
                    for(let i=0;i<5 && e;i++,e=e.parentElement){
                      const st=getComputedStyle(e);
                      if(e.tagName==='BUTTON'||e.getAttribute('role')==='button'||e.tagName==='A'||
                         e.onclick||st.cursor==='pointer'){targets.push(e);break;}
                    }
                  }
                  [...new Set(targets)].forEach(e=>e.click());
                  return targets.length;
                }""")
                if result:
                    clicked.extend(['Show More']*int(result)); did_click=True
                    await page.wait_for_timeout(400)
            except Exception: pass
        after=''
        try: after=await page.locator('body').inner_text(timeout=5000)
        except Exception: pass
        if not did_click or after==before: break
    # One short scroll pass triggers deferred rows, without the old long 8-step loop.
    try:
        await page.evaluate('window.scrollTo(0, Math.min(document.body.scrollHeight, window.innerHeight*2))')
        await page.wait_for_timeout(250)
        await page.evaluate('window.scrollTo(0,0)')
    except Exception: pass
    return clicked

async def scrape_lunate(page):
    """Read every visible holding row from Lunate's own Holdings DOM.

    The page's Fund Top Holdings section is progressively disclosed via its
    own Show More control.  A small browser-console helper expands that exact
    section, reads row-level DOM text, and returns an audited ticker/weight
    set with the adjacent As of date.  JSON network payload parsing and the
    older text parser remain fallbacks, not alternate data sources.
    """
    captured=[]
    def response_handler(resp):
        try: asyncio.create_task(_capture_json_response(resp,captured))
        except Exception: pass
    page.on('response',response_handler)
    if not await goto(page,LUNATE_URL,26000,wait_ms=1200):
        try: page.remove_listener('response',response_handler)
        except Exception: pass
        return {},None,{'json_payloads':0,'dom_rows':0,'body_chars':0,'page_title':''}

    heading_found=False
    try:
        # Wait for the exact Lunate holdings container shown in DevTools, not a generic page text match.
        await page.locator('#fundTopHoldings #HoldingsTopHoldings').wait_for(state='attached',timeout=18000)
        await page.locator('#fundTopHoldings').scroll_into_view_if_needed(timeout=5000)
        heading_found=True
    except Exception:
        try:
            heading=page.get_by_text(re.compile(r'Fund Top Holdings',re.I)).first
            await heading.wait_for(state='visible',timeout=5000)
            await heading.scroll_into_view_if_needed(timeout=3000)
            heading_found=True
        except Exception: pass

    console_capture={}
    console_error=None
    try:
        helper_path=ROOT/'tools'/'lunate_holdings_console.js'
        helper=helper_path.read_text(encoding='utf-8')
        await page.evaluate(helper)
        console_capture=await page.evaluate(
            "opts => window.__USGRWTH_LUNATE_CAPTURE__(opts)",
            {'aliases':ALIASES,'download':False,'maxClicks':10}
        ) or {}
    except Exception as exc:
        console_error=f'{type(exc).__name__}: {exc}'
        # Retain a DOM fallback if a CSP or page redesign prevents helper injection.
        await _expand_lunate_sections(page)
        await page.wait_for_timeout(900)

    # Allow React/Vue hydration and lazy content to finish before reading text/rows.
    await page.wait_for_timeout(700)
    try: txt=await page.locator('body').inner_text(timeout=12000)
    except Exception: txt=''
    rows=await extract_lunate_rows(page)
    dom_found=parse_lunate_dom_rows(rows)
    text_found,asof_text=parse_lunate_text(txt)

    structured_rows=console_capture.get('holdings') or []
    console_found={}
    for row in structured_rows:
        try:
            ticker=str(row.get('ticker') or '').upper()
            weight=num(row.get('weight'))
            if ticker in ALIASES and weight is not None and 0 < weight <= 50:
                console_found[ticker]=round(weight,4)
        except Exception: pass
    asof=console_capture.get('holdings_as_of') or asof_text

    # Also inspect any official Lunate JSON payloads observed during page load.
    try:
        resources=await page.evaluate("""() => performance.getEntriesByType('resource').map(x=>x.name).filter(u=>/(api|graphql|holding|portfolio|fund|etf)/i.test(u)).slice(-150)""")
    except Exception: resources=[]
    candidates=[]
    for url in resources:
        low=url.lower()
        if any(x['url']==url for x in captured): continue
        if not any(k in low for k in ('/api/','graphql','holding','portfolio','usgrwth','fund-detail','etf-detail','funddata')): continue
        if any(x in low for x in ('analytics','googletag','segment','telemetry','event')): continue
        if url not in candidates: candidates.append(url)
        if len(candidates)>=6: break
    async def fetch_candidate(url):
        try:
            r=await page.context.request.get(url,timeout=3500)
            if r.ok and 'json' in (r.headers.get('content-type','').lower()):
                return {'url':url,'payload':await r.json()}
        except Exception: return None
        return None
    if candidates:
        for item in await asyncio.gather(*(fetch_candidate(u) for u in candidates),return_exceptions=True):
            if isinstance(item,dict): captured.append(item)
    net_found=parse_lunate_json([x['payload'] for x in captured])
    if not asof: asof=parse_lunate_json_asof([x['payload'] for x in captured])

    # The console/DOM row capture is the primary reader because it associates a
    # company name with the percentage inside the same rendered row element.
    options=[('Console-DOM',console_found),('Lunate-UL-LI',dom_found),('visible-text',text_found),('JSON',net_found)]
    complete=[(name,values) for name,values in options if validate_weights(values,name)[0]]
    if complete:
        found=complete[0][1]
        chosen_source=complete[0][0]
    else:
        chosen_source,found=max(options,key=lambda item:len(item[1]))
    try: title=await page.title()
    except Exception: title=''
    diag={
        'json_payloads':len(captured),'json_tickers':sorted(net_found),
        'console_tickers':sorted(console_found),'console_rows':len(structured_rows),
        'console_equity_count':console_capture.get('equity_count'),
        'console_total_weight':console_capture.get('total_weight'),
        'console_as_of':console_capture.get('holdings_as_of'),
        'show_more_controls_clicked':console_capture.get('show_more_clicks',0),
        'exact_lunate_selector_used':console_capture.get('exact_selector_used',False),
        'direct_li_count':console_capture.get('direct_li_count',0),
        'hidden_li_count':console_capture.get('hidden_li_count',0),
        'console_row_samples':[re.sub(r'\s+',' ',str(x.get('row_text','')))[:180] for x in structured_rows[:12]],
        'console_error':console_error,
        'text_tickers':sorted(text_found),'dom_tickers':sorted(dom_found),
        'dom_rows':len(rows),'dom_direct_li_count':len(rows) if rows and rows[0].get('source')=='Lunate #HoldingsTopHoldings LI' else 0,'dom_hidden_li_count':sum(1 for x in rows if x.get('hidden')),'body_chars':len(txt),'page_title':title,
        'lunate_expected_selector':'#fundTopHoldings #HoldingsTopHoldings > li',
        'lunate_raw_li_count':len(rows),
        'lunate_raw_li_samples':[re.sub(r'\s+',' ',x.get('text',''))[:180] for x in rows[:35]],
        'resource_candidates':len(resources),'holdings_heading_found':heading_found,
        'selected_parse_source':chosen_source,
        'dom_row_samples':[re.sub(r'\s+',' ',x.get('text',''))[:150] for x in rows[:12]],
        'holdings_text_excerpt':(re.sub(r'\s+',' ',txt[max(0,re.search(r'Fund Top Holdings',txt,re.I).start()-80):][:1800]) if re.search(r'Fund Top Holdings',txt,re.I) else '')
    }
    try: page.remove_listener('response',response_handler)
    except Exception: pass
    print(f"[LUNATE CONSOLE] rows={len(structured_rows)} equities={console_capture.get('equity_count')} as_of={asof} show_more={console_capture.get('show_more_clicks',0)} direct_li={console_capture.get('direct_li_count',0)} hidden_li={console_capture.get('hidden_li_count',0)}")
    return found,asof,diag

async def scrape_tv_rows(page):
    result={}
    if not await goto(page,TRADINGVIEW_COMPONENTS,18000,wait_ms=500): return result
    previous=-1; stable=0
    # TradingView may place the components in an inner scroll viewport.
    for _ in range(14):
        try:
            count=await page.locator('img[src*="s3-symbol-logo.tradingview.com"],img[src*="symbol-logo"]').count()
            if count==previous: stable+=1
            else: stable=0
            if stable>=3 and count>=30: break
            previous=count
            await page.evaluate("""() => {
              const candidates=[...document.querySelectorAll('*')].filter(e=>{
                const st=getComputedStyle(e);
                return e.scrollHeight>e.clientHeight+200 && /(auto|scroll)/.test(st.overflowY);
              }).sort((a,b)=>(b.scrollHeight-b.clientHeight)-(a.scrollHeight-a.clientHeight));
              if(candidates.length){
                const e=candidates[0];
                e.scrollTop=Math.min(e.scrollHeight,e.scrollTop+Math.max(400,e.clientHeight*.8));
              }
              window.scrollBy(0,Math.max(500,window.innerHeight*.8));
            }""")
            await page.wait_for_timeout(550)
        except Exception: break
    try:
        rows=await page.locator('tr,[role="row"]').evaluate_all("els => els.map(r => ({text:(r.innerText||'').trim(),links:[...r.querySelectorAll('a')].map(a=>({href:a.href,text:(a.innerText||'').trim()})),imgs:[...r.querySelectorAll('img')].map(i=>i.currentSrc||i.src||i.dataset.src||'')})).filter(x=>x.imgs.length)")
    except Exception as e:
        print('[WARN] TradingView component rows could not be read:',e); rows=[]
    try:
        loose=await page.locator('img').evaluate_all("els => els.map(i => {const r=i.closest('tr,[role=\"row\"],[data-rowkey]') || i.parentElement?.parentElement?.parentElement; return {text:(r?.innerText||'')+' '+(i.alt||'')+' '+(i.title||''),links:[...(r?.querySelectorAll('a')||[])].map(a=>({href:a.href,text:a.innerText})),imgs:[i.currentSrc||i.src||i.dataset.src||'']};}).filter(x=>x.imgs.some(u=>u.includes('s3-symbol-logo.tradingview.com'))) ")
        rows.extend(loose)
    except Exception as e: print('[WARN] TradingView image DOM fallback:',e)
    for row in rows:
        links=row.get('links') or []; ticker=None
        for a in links:
            m=re.search(r'/symbols/(?:[A-Z0-9]+-)?([A-Z.]+)(?:/|\?|$)',a.get('href',''))
            if m:
                ticker=m.group(1).split('-')[-1]
                if ticker: break
        text=row.get('text','')
        if not ticker: ticker=match_ticker_from_name(text)
        imgs=[x for x in row.get('imgs',[]) if 's3-symbol-logo.tradingview.com' in x]
        if ticker and imgs: result[ticker]={'logo_url':imgs[0].replace('&amp;','&'),'row_text':text}
    return result

async def scrape_tv_individual_logos(page, tickers):
    """Fallback: visit each missing constituent's own TradingView symbol page."""
    result={}
    for ticker in tickers:
        exchange=TV_EXCHANGES.get(ticker)
        if not exchange: continue
        url=f'https://www.tradingview.com/symbols/{exchange}-{ticker}/'
        if not await goto(page,url,9000,wait_ms=350): continue
        try:
            try: await page.locator('img[src*="s3-symbol-logo.tradingview.com"]').first.wait_for(state='visible',timeout=2200)
            except Exception: pass
            imgs=await page.locator('img[src*="s3-symbol-logo.tradingview.com"]').evaluate_all(
                "els => els.map(i=>({src:i.currentSrc||i.src||i.dataset.src||'',alt:i.alt||'',title:i.title||'',parent:(i.parentElement?.innerText||'')})).filter(x=>x.src)")
        except Exception: imgs=[]
        if not imgs: continue
        # Prefer the logo associated with the ticker/company title, then the first symbol-logo asset.
        best=next((x for x in imgs if ticker.lower() in (x.get('alt','')+' '+x.get('title','')+' '+x.get('parent','')).lower()),imgs[0])
        result[ticker]={'logo_url':best['src'].replace('&amp;','&'),'row_text':best.get('parent','')}
    return result

def extract_logo_brand_color(body, content_type=''):
    # Prefer the dominant non-neutral fill in the source logo; fall back to the
    # curated initial brand color if the image format cannot be inspected.
    try:
        raw=body.decode('utf-8','ignore') if ('svg' in content_type or body[:100].lstrip().startswith(b'<svg') or b'<svg' in body[:300]) else ''
        colors=re.findall(r'#[0-9a-fA-F]{6}\b',raw)
        colors=[c.upper() for c in colors if c.upper() not in ('#FFFFFF','#000000','#F7F7F7','#111111','#222222')]
        if colors:
            return Counter(colors).most_common(1)[0][0]
    except Exception: pass
    return None

def safe_ext(url,content_type=''):
    path=urlparse(url).path.lower()
    for ext in ('.svg','.png','.webp','.jpg','.jpeg'):
        if path.endswith(ext): return ext
    if 'svg' in content_type: return '.svg'
    if 'png' in content_type: return '.png'
    if 'webp' in content_type: return '.webp'
    return '.img'

async def download_tv_logos(context, holdings, tvmap):
    count=0
    for h in holdings:
        tk=h.get('ticker')
        if tk=='CASH': continue
        existing=h.get('logo')
        if existing and (ROOT/existing).is_file() and (ROOT/existing).stat().st_size>100:
            continue
        match=tvmap.get(tk)
        if not match and tk in ('GOOG','GOOGL'):
            match=tvmap.get('GOOG') or tvmap.get('GOOGL')
        if not match: continue
        url=match.get('logo_url')
        if not url: continue
        try:
            response=await context.request.get(url,timeout=7000,headers={'Referer':'https://www.tradingview.com/'})
            if not response.ok: continue
            body=await response.body(); ctype=response.headers.get('content-type','')
            if len(body)<100 or len(body)>2_000_000 or not (ctype.startswith('image/') or url.lower().endswith('.svg')): continue
            ext=safe_ext(url,ctype); dest=ROOT/'logos'/f'{tk}{ext}'
            dest.write_bytes(body)
            h['logo']=f'logos/{tk}{ext}'
            h['logo_source']='TradingView S&P 500 components'
            detected=extract_logo_brand_color(body,ctype)
            if detected: h['brand_color']=detected
            count+=1
            # TradingView row text includes the exchange classification when available.
            if not h.get('sector'):
                h['sector']=''
        except Exception as e: print(f'[WARN] Logo {tk}: {e}')
    return count

def parse_stockanalysis_date(s):
    s=(s or '').strip()
    for fmt in ('%b %d, %Y','%b %d %Y','%Y-%m-%d','%B %d, %Y','%d %b %Y','%d %B %Y'):
        try:return datetime.strptime(s,fmt).strftime('%Y-%m-%d')
        except Exception: pass
    return None

def _parse_history_cells(cells):
    if not cells: return None
    date=parse_stockanalysis_date(str(cells[0])) or parse_date_any(str(cells[0]))
    if not date or len(cells)<5: return None
    vals=[num(x) for x in cells[1:]]
    # Date, Open, High, Low, Close, Adj Close, Change, Volume.
    close=vals[3] if len(vals)>=4 else None
    if close is None or close<=0: return None
    return {'date':date,'open':vals[0] if len(vals)>0 else None,'high':vals[1] if len(vals)>1 else None,
            'low':vals[2] if len(vals)>2 else None,'close':close,
            'adjusted_close':vals[4] if len(vals)>4 else None,
            'volume':int(vals[6]) if len(vals)>6 and vals[6] is not None else None}

async def _history_rows_from_page(page):
    # Try normal table rows, then every table (some builds omit tbody), then parsed visible text.
    for selector in ('table tbody tr','table tr'):
        try:
            rows=await page.locator(selector).evaluate_all("els => els.map(tr => [...tr.querySelectorAll('td,th')].map(td => (td.innerText||td.textContent||'').trim()))")
            pts=[]
            for cells in rows:
                p=_parse_history_cells(cells)
                if p: pts.append(p)
            if pts: return pts, len(rows), 'table'
        except Exception: pass
    try: body=await page.locator('body').inner_text(timeout=8000)
    except Exception: body=''
    pts=[]
    for line in body.splitlines():
        line=re.sub(r'\s+',' ',line).strip()
        m=re.match(r'^((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+20\d{2})\s+(.*)$',line,re.I)
        if not m: continue
        date=parse_stockanalysis_date(m.group(1))
        vals=re.findall(r'(?<![A-Za-z])[-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?',m.group(2))
        nums=[num(v) for v in vals]
        if date and len(nums)>=4 and nums[3] and nums[3]>0:
            pts.append({'date':date,'open':nums[0],'high':nums[1],'low':nums[2],'close':nums[3],
                        'adjusted_close':nums[4] if len(nums)>4 else None,'volume':int(nums[6]) if len(nums)>6 and nums[6] is not None else None})
    return pts,0,'body-text'

def _tv_points_from_payload(payload):
    """Parse TradingView timestamp/close arrays and websocket OHLC rows."""
    found={}
    def put(ts,close):
        try:
            stamp=float(ts); value=float(close)
            if stamp>10**12: stamp/=1000
            if stamp<1000000000 or value<=0 or not math.isfinite(value): return
            day=datetime.fromtimestamp(stamp,timezone.utc).strftime('%Y-%m-%d')
            found[day]={'date':day,'close':round(value,6)}
        except Exception: pass
    def walk(obj,depth=0):
        if depth>14: return
        if isinstance(obj,dict):
            for tk in ('t','time','timestamp','timestamps'):
                for ck in ('c','close','closes'):
                    ts=obj.get(tk); cs=obj.get(ck)
                    if isinstance(ts,(list,tuple)) and isinstance(cs,(list,tuple)) and len(ts)==len(cs):
                        for x,y in zip(ts,cs): put(x,y)
            row=obj.get('v')
            if isinstance(row,(list,tuple)) and len(row)>=5: put(row[0],row[4])
            for value in obj.values(): walk(value,depth+1)
        elif isinstance(obj,list):
            if obj and all(isinstance(row,(list,tuple)) and len(row)>=5 for row in obj[:min(5,len(obj))]):
                for row in obj: put(row[0],row[4])
            else:
                for value in obj[:100000]: walk(value,depth+1)
    walk(payload)
    return sorted(found.values(),key=lambda x:x['date'])

async def fetch_tradingview_history(page):
    """Collect the ALL-time price series from the exact TradingView symbol page."""
    captured=[]
    websocket_frames=[]
    def on_websocket(ws):
        def on_frame(payload):
            try:
                if isinstance(payload,bytes): payload=payload.decode('utf-8','ignore')
                for chunk in re.split(r'~m~\d+~m~',str(payload)):
                    chunk=chunk.strip()
                    if not chunk or chunk in ('~h~','"~h~"'): continue
                    try:
                        obj=json.loads(chunk)
                        points=_tv_points_from_payload(obj)
                        if points: websocket_frames.append({'url':ws.url,'points':points})
                    except Exception: pass
            except Exception: pass
        try: ws.on('framereceived',on_frame)
        except Exception: pass
    async def on_response(resp):
        try:
            if 'tradingview.com' not in resp.url.lower(): return
            if 'json' not in (resp.headers.get('content-type') or '').lower(): return
            payload=await resp.json()
            points=_tv_points_from_payload(payload)
            if points: captured.append({'url':resp.url,'points':points})
        except Exception: pass
    page.on('response',on_response)
    page.on('websocket',on_websocket)
    ok=await goto(page,TRADINGVIEW_HISTORY,25000,wait_ms=5000)
    if ok:
        try:
            await page.locator('body').evaluate('(e)=>e.scrollIntoView({block:"end"})')
            await page.wait_for_timeout(8000)
        except Exception: pass
    try: page.remove_listener('response',on_response)
    except Exception: pass
    candidates=captured+websocket_frames
    if not candidates:
        return [],{'page_loaded':bool(ok),'http_series_payloads':0,'websocket_series_payloads':0,
                   'note':'TradingView page loaded but no dated chart-series payload was exposed.'}
    best=max(candidates,key=lambda x:len(x['points']))
    return best['points'],{'page_loaded':bool(ok),'http_series_payloads':len(captured),
        'websocket_series_payloads':len(websocket_frames),
        'candidates':[{'url':x['url'],'points':len(x['points']),'start':x['points'][0]['date'],'end':x['points'][-1]['date']} for x in candidates],
        'selected_points':len(best['points']),'selected_start':best['points'][0]['date'],'selected_end':best['points'][-1]['date']}

async def launch_compatible_browser(playwright, report):
    """Prefer an already-installed system browser on Windows; install PW Chromium only as last resort."""
    failures=[]
    for channel in ('chrome','msedge'):
        try:
            browser=await playwright.chromium.launch(channel=channel, headless=True)
            report.setdefault('browser',{})['engine']=channel
            report['browser']['managed_chromium_install_needed']=False
            print(f'[INFO] Using installed {channel} browser for Lunate and TradingView.')
            return browser
        except Exception as exc:
            failures.append(f'{channel}: {type(exc).__name__}: {exc}')
    try:
        browser=await playwright.chromium.launch(headless=True)
        report.setdefault('browser',{})['engine']='playwright-chromium'
        report['browser']['managed_chromium_install_needed']=False
        print('[INFO] Using Playwright-managed Chromium.')
        return browser
    except Exception as exc:
        launch_error=str(exc)
        failures.append(f'playwright-chromium: {type(exc).__name__}: {launch_error}')
        missing_browser=("executable doesn't exist" in launch_error.lower() or
                         'please run the following command' in launch_error.lower())
        if not missing_browser:
            raise RuntimeError('تعذر تشغيل Chrome أو Edge أو Chromium. تفاصيل المحاولات: ' + ' | '.join(failures)) from exc
    print('[INFO] No installed browser channel was launchable; installing Playwright Chromium as final fallback...')
    try:
        install=subprocess.run([sys.executable,'-m','playwright','install','chromium'],
                               cwd=str(ROOT),capture_output=True,text=True,
                               encoding='utf-8',errors='replace',timeout=420)
        if install.stdout: print(install.stdout[-6000:])
        if install.stderr: print(install.stderr[-6000:])
        if install.returncode:
            raise RuntimeError(f'Playwright Chromium installation failed (exit {install.returncode}).')
        browser=await playwright.chromium.launch(headless=True)
        report.setdefault('browser',{})['engine']='playwright-chromium-installed'
        report['browser']['managed_chromium_install_needed']=True
        return browser
    except Exception as exc:
        report['browser']={'engine':None,'attempt_failures':failures,'install_error':f'{type(exc).__name__}: {exc}'}
        raise RuntimeError('تعذر تشغيل المتصفح. جُرّب Chrome وEdge ثم Chromium، وفشلت جميع المحاولات: ' + ' | '.join(failures) + f' | fallback: {exc}') from exc


async def main(force=False):
    data=load_data(); meta=data.setdefault('meta',{})
    original_content=json.dumps({'holdings':data.get('holdings',[]),'history':data.get('history',[])},sort_keys=True,ensure_ascii=False)
    fresh,age=update_is_fresh(data)
    if fresh and not force:
        print(json.dumps({'update_status':'cache-fresh','skipped':True,
                          'message':f"Local cache is fresh ({age:.2f}h old); no source downloads needed.",
                          'holdings_count':meta.get('holdings_count',0),
                          'history_points':meta.get('history_points',len(data.get('history',[]))),
                          'logos_available_total':sum(1 for h in data.get('holdings',[]) if h.get('ticker')!='CASH' and logo_file_valid(h))},ensure_ascii=False,indent=2))
        return 0
    meta['last_attempt_at']=now_iso()
    try: previous_report=json.loads(LOG_FILE.read_text(encoding='utf-8'))
    except Exception: previous_report={}
    report={'attempted_at':meta['last_attempt_at'],'holdings_source':None,'holdings_count':0,'history_source':None,'history_count':0,'logos_downloaded':0,'errors':[], 'skipped_sources':[], 'phase_seconds':{}}
    try:
        from playwright.async_api import async_playwright
    except Exception:
        meta['update_status']='offline-cache';meta['update_message']='Playwright غير مثبت. البيانات المحفوظة لم تتغير. شغّل run.bat لتثبيت المتطلبات.'
        save_json_atomic(DATA_FILE,data);save_json_atomic(LOG_FILE,report);return 2

    async with async_playwright() as p:
        browser=None
        try:
            browser=await launch_compatible_browser(p,report)
            context=await browser.new_context(user_agent='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36',locale='en-US',viewport={'width':1440,'height':1000})
            page=await context.new_page()
            page.set_default_navigation_timeout(18000)
            page.set_default_timeout(7000)

            # 1) Holdings: official Lunate first; never substitute incomplete data.
            phase=time.monotonic()
            try:
                found,asof,lunate_diag=await asyncio.wait_for(scrape_lunate(page),timeout=42)
            except asyncio.TimeoutError:
                found,asof,lunate_diag={},None,{'timeout_seconds':42,'selected_parse_source':'timeout'}
                report['errors'].append('Lunate extraction timed out after 42 seconds; cached holdings retained.')
            report['phase_seconds']['lunate']=round(time.monotonic()-phase,2)
            report['lunate_diagnostics']=lunate_diag
            valid,count,total=validate_weights(found,'Lunate')
            asof_ok,asof_reason=not_older_asof(asof,meta.get('holdings_as_of'))
            if valid and asof_ok:
                report['holdings_source']='Lunate official';report['holdings_count']=count
                report['holdings_as_of']=asof
            else:
                if not valid:
                    report['errors'].append(f'Lunate holdings failed validation: count={count}, total={total:.2f}%')
                if valid and not asof_ok:
                    report['errors'].append(f'Lunate basket rejected to prevent stale/undated update: {asof_reason}.')
                report['errors'].append('Cached holdings retained. An incomplete, older, or undated holdings snapshot is never allowed to replace the saved basket.')
                valid=False

            if valid:
                by={h['ticker']:h for h in data.get('holdings',[])}
                aliases_by_ticker={tk:aliases for tk,aliases in ALIASES.items()}
                refreshed=[]
                for tk,w in found.items():
                    h=dict(by.get(tk,{}))
                    if not h:
                        label=(aliases_by_ticker.get(tk) or [tk])[0]
                        h={'ticker':tk,'name':label,'short_name':label,'sector':'',
                           'tradingview':f'https://www.tradingview.com/symbols/{tk}/',
                           'description':'مكوّن ضمن المحفظة الاستثمارية للصندوق.'}
                    h['ticker']=tk;h['weight']=w
                    refreshed.append(h)
                # Lunate's top-holdings disclosure may list equities only; preserve the cached cash row.
                if 'CASH' not in found and by.get('CASH'):
                    residual=round(max(0.0,100.0-sum(float(v) for k,v in found.items() if k!='CASH')),4)
                    if 0.001 <= residual <= 1.5:
                        cash_row=dict(by['CASH']); cash_row['weight']=residual
                        refreshed.append(cash_row)
                data['holdings']=sorted(refreshed,key=lambda h:float(h.get('weight') or 0),reverse=True)
                if asof: meta['holdings_as_of']=asof
                meta['holdings_source']=report['holdings_source']
                meta['holdings_verified_at']=now_iso()
                meta['weights_sum']=round(sum(float(h.get('weight') or 0) for h in data['holdings']),2)
                meta['holdings_count']=sum(1 for h in data['holdings'] if h.get('ticker')!='CASH')
                meta['cash_included']=any(h.get('ticker')=='CASH' for h in data['holdings'])
                meta['data_quality']='live-validated'
            else:
                meta['data_quality']='cached-holdings-retained'

            # 2) Logos: use the complete local cache; do not revisit TradingView when all 30 exist.
            holdings_for_logos=data.get('holdings',[])
            missing_logo_tickers=[h['ticker'] for h in holdings_for_logos
                                  if h.get('ticker')!='CASH' and not logo_file_valid(h)]
            tvmap={}
            if not missing_logo_tickers:
                report['logos_skipped_cached']=30
                report['tradingview_component_matches']=0
                report['tradingview_individual_page_matches']=0
                report['tradingview_logo_matches']=0
            else:
                phase=time.monotonic()
                try:
                    tvmap=await asyncio.wait_for(scrape_tv_rows(page),timeout=22)
                except asyncio.TimeoutError:
                    report['errors'].append('TradingView components timed out; existing local logos retained.')
                report['phase_seconds']['tradingview_components']=round(time.monotonic()-phase,2)
                for h in holdings_for_logos:
                    if h.get('ticker') in tvmap and not h.get('sector'):
                        txt=tvmap[h['ticker']].get('row_text','')
                        for sector in ('Electronic technology','Technology services','Health technology','Retail trade','Consumer durables','Finance','Communications','Energy minerals','Health services'):
                            if sector.lower() in txt.lower(): h['sector']=sector;break
                missing_logo_tickers=[h['ticker'] for h in holdings_for_logos
                                      if h.get('ticker')!='CASH' and not logo_file_valid(h) and h.get('ticker') not in tvmap]
                if missing_logo_tickers:
                    try:
                        individual_map=await asyncio.wait_for(scrape_tv_individual_logos(page,missing_logo_tickers[:10]),timeout=24)
                        tvmap.update(individual_map)
                    except asyncio.TimeoutError:
                        report['errors'].append('Individual TradingView logo lookup hit its 24-second limit; remaining logos kept as ticker text.')
                report['tradingview_component_matches']=len(set(tvmap)-set())
                report['tradingview_individual_page_matches']=0
                report['tradingview_logo_matches']=len(tvmap)
                try:
                    report['logos_downloaded']=await asyncio.wait_for(download_tv_logos(context,holdings_for_logos,tvmap),timeout=18)
                except asyncio.TimeoutError:
                    report['errors'].append('Logo download phase timed out; already saved logo files were preserved.')
            rebuild_adaptive_logos(holdings_for_logos)
            available_logos=sum(1 for h in holdings_for_logos if h.get('ticker')!='CASH' and logo_file_valid(h))
            report['logos_available_total']=available_logos
            report['logos_missing']=[h.get('ticker') for h in holdings_for_logos if h.get('ticker')!='CASH' and not logo_file_valid(h)]
            if available_logos<30:
                report['errors'].append(f'Logos currently available for {available_logos}/30 holdings.')

            # 3) Price history: TradingView ADX:USGRWTH ALL-time is the ONLY source.
            phase=time.monotonic()
            try:
                tv_hist,tv_diag=await asyncio.wait_for(fetch_tradingview_history(page),timeout=55)
            except asyncio.TimeoutError:
                tv_hist=[];tv_diag={'timeout_seconds':55}
                report['errors'].append('TradingView ALL-time history extraction timed out; saved history retained.')
            except Exception as exc:
                tv_hist=[];tv_diag={'error':f'{type(exc).__name__}: {exc}'}
                report['errors'].append('TradingView history extraction failed; saved history retained.')
            report['phase_seconds']['tradingview_history']=round(time.monotonic()-phase,2)
            report['tradingview_history_diagnostics']=tv_diag
            # A valid history needs dated positive closes and multiple observations.
            tv_hist=[x for x in tv_hist if x.get('date') and num(x.get('close')) and num(x.get('close'))>0]
            tv_hist=sorted({x['date']:x for x in tv_hist}.values(),key=lambda x:x['date'])
            tv_all_time_valid=bool(len(tv_hist)>=2 and tv_hist[0]['date'] <= '2022-07-15')
            if tv_all_time_valid:
                data['history']=tv_hist
                meta['history_source']='TradingView ADX:USGRWTH · ALL'
                meta['history_quality']='tradingview-all-time'
                meta['history_points']=len(tv_hist)
                meta['history_start_date']=tv_hist[0]['date']
                meta['history_end_date']=tv_hist[-1]['date']
                meta['history_reaches_inception']=bool(tv_hist[0]['date'] <= '2022-07-15')
                meta['history_inception_coverage']=meta['history_reaches_inception']
                latest=tv_hist[-1]
                meta['last_price']=latest['close']
                meta['last_price_date']=latest['date']
                meta['last_price_currency']='AED'
                meta['last_price_source']='TradingView ADX:USGRWTH · ALL'
                meta['last_price_verified_at']=now_iso()
                report['history_source']='TradingView ADX:USGRWTH · ALL'
                report['history_count']=len(tv_hist)
                report['history_start_date']=tv_hist[0]['date']
                report['history_end_date']=tv_hist[-1]['date']
                report['latest_price_date']=latest['date']
                report['latest_price']=latest['close']
                report['latest_price_source']='TradingView ADX:USGRWTH · ALL'
                if len(tv_hist)>=2:
                    prev=tv_hist[-2]['close']
                    if prev: meta['last_price_change_pct']=round((latest['close']/prev-1)*100,2)
            else:
                report['errors'].append(f'TradingView ALL-time chart did not return a validated full series from fund inception; no unverified points were imported.')
                meta['history_quality']='awaiting-tradingview-all-time-import'
                meta['history_reaches_inception']=bool(data.get('history') and sorted(data['history'],key=lambda x:x.get('date',''))[0].get('date','') <= '2022-07-15')
                report['history_source']='TradingView ADX:USGRWTH · ALL (no new validated data)'

            history_is_adequate=tv_all_time_valid

            # Update metadata and save even when one optional component failed.
            check_time=now_iso()
            meta['last_attempt_at']=check_time
            meta['last_checked_at']=check_time
            meta['verification_sources']={'holdings':LUNATE_URL,'history':TRADINGVIEW_HISTORY,'verified_at':check_time}
            meta['holdings_source']='Lunate official ETF holdings page'
            if history_is_adequate: meta['history_source']='TradingView ADX:USGRWTH · ALL'
            # Verification time advances only when one of the two approved sources supplies validated data.
            if valid or history_is_adequate:
                meta['last_verified_at']=check_time
            # updated_at/content_updated_at move only when underlying holdings or price history changed.
            latest_content=json.dumps({'holdings':data.get('holdings',[]),'history':data.get('history',[])},sort_keys=True,ensure_ascii=False)
            if latest_content != original_content:
                meta['content_updated_at']=check_time
                meta['updated_at']=check_time
            if valid and history_is_adequate:
                meta['update_status']='live-success'
                meta['update_message']=f"تم التحقق من الأوزان من Lunate ومن سجل الأسعار من TradingView فقط. الشعارات المتاحة: {available_logos}/30."
            else:
                meta['update_status']='live-partial'
                reasons=[]
                if not valid:
                    reasons.append(f'لم تُعتمد أوزان جديدة من Lunate؛ اللقطة المعروضة ما تزال بتاريخ {meta.get("holdings_as_of") or "غير معروف"}')
                    reasons.append(f'تشخيص قراءة Lunate: صفوف DOM={lunate_diag.get("lunate_raw_li_count", lunate_diag.get("dom_rows", 0))}، صفوف مطابقة للشركات={count}، التاريخ المقروء={asof or "غير متاح"}')
                if not history_is_adequate: reasons.append('تعذر استخراج سلسلة تاريخية موثقة من TradingView؛ احتُفظ بالسجل السابق')
                if available_logos<30: reasons.append(f'الشعارات المتاحة {available_logos}/30')
                meta['update_message']='تحديث جزئي: '+'؛ '.join(reasons)+'.'
            report['last_available_holdings_date']=meta.get('holdings_as_of')
            report['last_available_price_date']=meta.get('last_price_date')
            report['last_available_price']=meta.get('last_price')
            report['last_checked_at']=meta.get('last_checked_at')
            report['update_status']=meta['update_status']
            report['phase_seconds']['total']=round(sum(report.get('phase_seconds',{}).values()),2)
            report['finished_at']=now_iso()
            save_json_atomic(DATA_FILE,data);save_json_atomic(LOG_FILE,report)
            print(json.dumps(report,ensure_ascii=False,indent=2))
            # Exit code 0 means the core data pipeline passed; 2 means safe partial
            # update with cache retained, rather than falsely claiming success.
            return 0 if valid and history_is_adequate else 2
        except Exception as e:
            report['errors'].append(f'{type(e).__name__}: {e}')
            report['traceback']=traceback.format_exc(limit=5)
            meta['update_status']='live-partial';meta['update_message']='تعثر التحديث. احتفظ البرنامج بكل البيانات السابقة دون استبدالها.'
            meta['last_attempt_at']=now_iso()
            save_json_atomic(DATA_FILE,data);save_json_atomic(LOG_FILE,report)
            print(report['traceback'],file=sys.stderr)
            return 1
        finally:
            if browser:
                try: await browser.close()
                except Exception: pass

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='USGRWTH cached-first data updater')
    parser.add_argument('--force',action='store_true',help='bypass the six-hour cache freshness gate')
    args=parser.parse_args()
    try: raise SystemExit(asyncio.run(main(force=args.force)))
    except KeyboardInterrupt: raise SystemExit(130)
