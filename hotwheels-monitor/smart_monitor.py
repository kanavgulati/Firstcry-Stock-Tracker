import os, re, json, time, logging, html
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse
import requests
import threading
from queue import Queue, Empty
from playwright.sync_api import sync_playwright

PIN = '110034'
CATEGORY = 'https://www.firstcry.com/hotwheels/5/0/113'
STATE = Path(__file__).with_name('smart_state.json')
BRANDS = r'chevelle|el camino|firebird|trans am|volkswahen|dino 206|dino 246|shelby cobra|nissan|skyline|gt[ -]?r|porsche|bmw|pagani|ferrari|lamborghini|mclaren|mercedes|audi|toyota|honda|mazda|bugatti|koenigsegg|ford|aston martin|chevrolet|chevy|dodge|pontiac|cadillac|buick|plymouth|volkswagen|vw|subaru|mitsubishi|lotus|jaguar|land rover|range rover|jeep|renault|peugeot|fiat|alfa romeo|maserati|volvo|tesla|hyundai|kia|acura|lexus|datsun|lancia|mini cooper|gmc|ram|bentley|rolls royce|rimac|mcmurtry|polestar|rivian|holden|suzuki|isuzu|delorean|hummer|mercury|lincoln|chrysler|saleen|shelby|corvette|mustang|camaro|viper|nsx|supra|amg|mercedes[ -]benz|aston[ -]martin|rolls[ -]royce|mclaren|mc[ -]murtry|koenigsegg|koenigseg|lamborgini|porshe|porche|ferarri|ferrari|nismo|skoda|cupra|opel|vauxhall|saab|triumph|abarth|alpine|citroen|citroën|proton|perodua|tata|mahindra|lucid|hennessey|ssc|vector|de tomaso|detomaso|pininfarina|gordon murray|brabham|williams racing|red bull racing|haas f1|racing bulls|kick sauber'
WATCHLIST = {
    '25045161': {'title': 'Nissan Skyline GT-R BNR34 Black', 'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-nissan-skyline-gt-rbnr34-die-cast-car-from-hw-j-importss-series-199-250-black/25045161/product-detail'},
    '25045656': {'title': 'Porsche 911 GT3 RS Cyan', 'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-porsche-911-gt3-rs-die-cast-model-cyan/25045656/product-detail'},
    '25045642': {'title': 'McLaren F1 Royal Blue', 'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-mclaren-f1hw-fan-driven-series-die-cast-mode-royal-blue/25045642/product-detail'},
}
PRIORITY = r'nissan|skyline|gt[ -]?r|porsche|porshe|porche|bmw|pagani|ferrari|ferarri|lamborghini|lamborgini|mclaren|bugatti|koenigsegg|mercedes|supra|nsx'
WATCH_TERMS = {'25045161': ('nissan','skyline','black'), '25045656': ('porsche','911','gt3','cyan'), '25045642': ('mclaren','f1','blue')}
logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
def norm(s): return re.sub(r'[^a-z0-9]', '', re.sub(r'&', ' and ', s.lower()))

def valid_product_url(url):
    u=urlparse(url)
    return u.scheme=='https' and u.hostname=='www.firstcry.com' and u.path.lower().startswith('/hot-wheels/') and bool(pid(url))

def pid(url):
    m = re.search(r'/(\d+)/product-detail', urlparse(url).path)
    return m.group(1) if m else None

def eligible(title):
    if not re.search(r'\b(?:'+BRANDS+r')\b',title,re.I): return False
    if re.search(r'\b(?:monster trucks?|combo|bundle|assorted|assortment|random|mystery|track set|color may vary|colour may vary|style may vary)\b',title,re.I): return False
    if re.search(r'\b(?:pack of|\d+[ -]pack|multipack|multi-pack)\b',title,re.I):
        # Only explicitly named licensed collections, not generic mixed packs.
        return bool(re.search(r'\b(?:ferrari|porsche|nissan|bmw|lamborghini|mclaren|toyota|ford|honda|mercedes|audi|pagani|bugatti)\s+(?:\d+[ -]pack|pack of|multipack|multi-pack)\b',title,re.I))
    return True

QUARANTINE_RECHECK=86400

def quarantine_url(state, url, destination):
    key=pid(url)
    if key:
        state.setdefault('url_quarantine',{})[key]={'url':url,'destination':destination,'checked':time.time()}

def queue_allowed(key,item,quarantine,found,now):
    url=item.get('url','')
    if not valid_product_url(url): return False
    bad=quarantine.get(pid(url))
    if not bad: return True
    # A fresh category link may rehabilitate an ID, but repeated identical
    # redirects must not consume every scan. Group aliases are not blacklisted.
    fresh=found.get(key,{}).get('url')==url and pid(url)==key
    return bool(fresh and (url!=bad['url'] or now-bad['checked']>=QUARANTINE_RECHECK))

def visible(loc): return [x for x in loc.all() if x.is_visible()]
def save(state):
    tmp=STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(state,indent=2)); tmp.replace(STATE)

class AccessRejected(Exception):
    pass

class TechnicalFailure(Exception):
    pass

def discover(page):
    found={}
    raw=set()
    for source in (CATEGORY+'?sort=newarrivals', CATEGORY, CATEGORY+'?sort=bestseller'):
        try:
            response = page.goto(source,wait_until='domcontentloaded',timeout=20000)
            if response and response.status in (403, 429):
                raise AccessRejected(f'Discovery HTTP {response.status}; stopping requests')
            if not response or response.status != 200:
                logging.warning('Discovery HTTP %s', response.status if response else 'no response')
                continue
            page.wait_for_timeout(1500)
            for _ in range(8):
                page.evaluate('window.scrollTo(0, document.body.scrollHeight)')
                page.wait_for_timeout(600)
            links=page.locator('a[href*="/product-detail"]').evaluate_all('(els)=>els.map(e=>e.href)')
            count=0
            for href in links:
                url=urljoin(CATEGORY,href).split('?')[0]; key=pid(url)
                if not key or urlparse(url).hostname!='www.firstcry.com' or '/hot-wheels/' not in url.lower(): continue
                raw.add(key)
                title=urlparse(url).path.split('/')[-3].replace('-',' ')
                if True:
                    if key not in found: count+=1
                    found[key]={'url':url,'title':title}
            logging.info('Discovery %s: %d additional listing IDs',source,count)
        except AccessRejected:
            raise
        except Exception as e:
            logging.warning('Discovery source failed: %s',type(e).__name__)
    logging.info('Discovery totals: %d raw IDs, %d listing IDs',len(raw),len(found))
    return found

def unconfirmed(key, reason):
    logging.info('%s verification: %s', key, reason)
    return None

def variants(page):
    rows = page.locator('.scrolling-wrapper .card-div img[data-color]').evaluate_all("""els => els.map(e => ({title:e.alt || e.title, src:e.getAttribute('src'), active:e.classList.contains('active'), unavailable:e.classList.contains('inactive') || e.closest('.card-div').classList.contains('inactive') || !!e.closest('.card-div').querySelector('.outofstockcolor'), color:e.dataset.color}))""")
    result = {}
    for row in rows:
        m = re.search(r'/([0-9]+)a\.(?:webp|jpg|png)', row['src'] or '', re.I)
        if m and row['title'] and re.search(r'\bhot\s*wheels?\b',row['title'],re.I):
            row['photo'] = urljoin(page.url,row['src'])
            result[m.group(1)] = row
    return result

def set_pin(page):
    for field in visible(page.locator('input.pin_in'))[:1]:
        field.fill(PIN)
        buttons=visible(page.locator('#pinSubmit'))
        if buttons: buttons[0].click(timeout=3000)
        else: field.press('Enter')
        page.wait_for_timeout(1200)
    for field in visible(page.locator('input.changepincode'))[:1]:
        if field.input_value()!=PIN:
            field.fill(PIN)
            buttons=visible(page.locator('.changepin'))
            if buttons: buttons[0].click(timeout=3000)
            else: field.press('Enter')
            page.wait_for_timeout(1200)
    return any(x.input_value()==PIN for x in visible(page.locator('input.changepincode')))

def delivery_text(page):
    # Same-day delivery may be rendered outside p.charges.
    for selector in ('p.charges', 'text=/Get it (?:by|today|tomorrow)/i'):
        for el in visible(page.locator(selector)):
            text = ' '.join(el.inner_text().split())
            if len(text) <= 250 and re.search(r'get it (?:by|today|tomorrow)', text, re.I):
                return text
    return ''

def purchase_state(page):
    cart=any(x.is_enabled() and x.get_attribute('aria-disabled')!='true' and 'ADD TO CART' in x.inner_text().upper() for x in visible(page.locator('.add_to_cart')))
    notify=bool(visible(page.get_by_text('NOTIFY ME',exact=True)))
    pin_ok=any(x.input_value()==PIN for x in visible(page.locator('input.changepincode')))
    return cart, notify, pin_ok, delivery_text(page)

def heading(page):
    headings=visible(page.locator('h1'))
    return headings[0].inner_text().strip() if headings else ''

def verify_selected(page,key,row):
    end=time.monotonic()+4
    while True:
        current=variants(page).get(key,{})
        actual=heading(page)
        identity=current.get('active') and not current.get('unavailable') and norm(actual)==norm(row['title'])
        cart,notify,pin_ok,delivery=purchase_state(page)
        if identity and cart and not notify and pin_ok and delivery: break
        if time.monotonic()>=end:
            logging.info('%s unconfirmed: identity=%s heading=%r cart=%s notify=%s pin=%s delivery=%s',key,identity,actual,cart,notify,pin_ok,bool(delivery))
            logging.info("Variant diagnostic: expected=%r active=%s URL=%s", row["title"], current.get("active"), page.url)
            return None
        page.wait_for_timeout(250)
    prices=visible(page.locator('.mProdprice .prod-price[data-price]'))
    return dict(status='available',title=actual,price=prices[0].get_attribute('data-price') if prices else 'Not available',delivery=delivery,photo=row['photo'])

def standalone(page,key):
    # Require structured product identity, not the URL slug alone.
    actual=heading(page)
    if not actual:
        logging.info('Standalone %s missing heading URL=%s',key,page.url); return None
    if not eligible(actual):
        logging.info('Standalone %s excluded by name filter: %r URL=%s',key,actual,page.url)
        return {'status':'excluded','title':actual}
    if pid(page.url)!=key:
        logging.info('Standalone %s URL ID mismatch: heading=%r URL=%s',key,actual,page.url); return None
    matched=None
    candidates=[]
    for raw in page.locator('script[type="application/ld+json"]').all_text_contents():
        try: stack=[json.loads(raw)]
        except ValueError: continue
        while stack:
            node=stack.pop()
            if isinstance(node,list): stack.extend(node); continue
            if not isinstance(node,dict): continue
            stack.extend(v for v in node.values() if isinstance(v,(dict,list)))
            if 'Product' in node.get('@type',[]):
                candidates.append((node.get('sku'),node.get('url'),node.get('name')))
            if 'Product' in node.get('@type',[]) and (str(node.get('sku',''))==key or pid(str(node.get('url','')))==key) and norm(str(node.get('name','')))==norm(actual):
                matched=node; break
        if matched: break
    if not matched:
        logging.info('%s standalone metadata mismatch: heading=%r candidates=%r URL=%s',key,actual,candidates[:5],page.url); return None
    cart,notify,pin_ok,delivery=purchase_state(page)
    if notify and not cart:
        return dict(status='out_of_stock' if pin_ok else 'likely_out_of_stock',title=actual)
    if not (cart and not notify and pin_ok and delivery):
        logging.info('Standalone %s stock unconfirmed: heading=%r cart=%s notify=%s pin=%s delivery=%r URL=%s',key,actual,cart,notify,pin_ok,delivery,page.url); return None
    prices=visible(page.locator('.mProdprice .prod-price[data-price]'))
    return dict(status='available',title=actual,price=prices[0].get_attribute('data-price') if prices else 'Not available',delivery=delivery,photo=None)


def send(message, photo=None, buy_url=None, parse_mode=None):
    try:
        base = 'https://api.telegram.org/bot'+os.environ['TELEGRAM_BOT_TOKEN']+'/'
        payload = {'chat_id':os.environ['TELEGRAM_CHAT_ID']}
        if parse_mode: payload['parse_mode'] = parse_mode
        if buy_url:
            payload['reply_markup'] = {'inline_keyboard': [[{'text':'Buy Now — FirstCry','url':buy_url}]]}
        if photo and len(message) <= 1000:
            try:
                r = requests.post(base+'sendPhoto', json={**payload,'photo':photo,'caption':message},timeout=15)
                if r.status_code==200 and r.json().get('ok') is True:
                    logging.info('Telegram photo alert sent'); return True
                logging.info('Photo rejected; sending text alert')
            except requests.RequestException:
                logging.warning('Photo delivery uncertain; attempting text fallback')
            except ValueError:
                logging.warning('Photo response invalid; attempting text fallback')
        r=requests.post(base+'sendMessage',json={**payload,'text':message,'disable_web_page_preview':True},timeout=15)
        data=r.json()
        ok=r.status_code==200 and data.get('ok') is True
        if ok: logging.info('Telegram %s sent', 'summary' if parse_mode else 'text alert')
        else: logging.warning('Telegram rejected: HTTP %s, %s', r.status_code, str(data.get('description',''))[:300])
        return ok
    except Exception: logging.warning('Telegram send failed'); return False

SUMMARY_TTL = 20 * 60
SUMMARY_INTERVAL = 30 * 60

def stock_summary(state):
    groups = ({}, {})
    now = time.time()
    for key, record in state.get('history', {}).items():
        if record.get('status') != 'available': continue
        item = state.get('catalog', {}).get(key, {})
        title = record.get('title') or item.get('title')
        if not title: continue
        title = re.sub(r'^hot wheels\s+', '', title, flags=re.I).strip()
        confirmed = record.get('confirmed', 0) or 0
        fresh = confirmed > 0 and now-confirmed <= SUMMARY_TTL and record.get('latest_result') == 'available'
        duplicate = 'fiat-beast-red' if re.search(r'fiat beast of (?:turn|turin|rurin)', title, re.I) and re.search(r'\bred\b', title, re.I) else norm(title)
        group = groups[0 if fresh else 1]
        if duplicate not in group or confirmed > group[duplicate][1]:
            group[duplicate] = (title, confirmed, item.get('url', ''))
    for key in groups[0]: groups[1].pop(key, None)
    lines = []
    signature = []
    for heading, group in zip(('🟢 RECENTLY VERIFIED IN STOCK', '🟡 PREVIOUSLY AVAILABLE — UNCONFIRMED'), groups):
        lines.append(f'<b>{heading} ({len(group)})</b>')
        if not group: lines.append('None')
        for i, (title, confirmed, url) in enumerate(sorted(group.values(), key=lambda x:x[0].casefold()), 1):
            name = html.escape(title)
            if valid_product_url(url):
                name = f'<a href="{html.escape(url, quote=True)}">{name}</a>'
            stamp = datetime.fromtimestamp(confirmed, timezone(timedelta(hours=5, minutes=30))).strftime('%d %b %H:%M IST') if confirmed else 'time unknown'
            line = f'{i}. {name} — {stamp}'
            lines.append(line)
        lines.append('')
        signature.append(sorted(group.keys()))
    lines.append('Links open product groups; select the named car. Checkout not verified. Recent = within 20 minutes, with no subsequent unconfirmed check.')
    pages=[]; chunk=[]
    for line in lines:
        if chunk and sum(len(x)+1 for x in chunk)+len(line)>3400:
            pages.append('\n'.join(chunk)); chunk=[]
        chunk.append(line)
    if chunk: pages.append('\n'.join(chunk))
    return pages, signature

def main():
    state=json.loads(STATE.read_text()) if STATE.exists() else {}
    catalog=state.setdefault('catalog',{})
    history=state.setdefault('history',{})
    listings=state.setdefault('group_listings',{})
    memberships=state.setdefault('variant_groups',{})
    checked_groups=state.setdefault('group_checked',{})
    relevance=state.setdefault('group_relevance',{})
    if not state.get('variant_v7_migrated'):
        state['legacy_history_v6']=json.loads(json.dumps(history))
        for record in history.values(): record['latest_result']='unconfirmed'
        state['variant_v7_migrated']=True
    quarantine=state.setdefault('url_quarantine',{})
    listings.update({k:v for k,v in catalog.items() if k not in listings and valid_product_url(v.get('url',''))})
    listings.update(WATCHLIST)
    # Quarantine legacy unrelated URLs without deleting stock history.
    for k,item in list(listings.items()):
        if not valid_product_url(item.get('url','')):
            logging.warning('Quarantined unrelated listing %s URL=%s',k,item.get('url'))
            del listings[k]
    for k,item in catalog.items():
        if not valid_product_url(item.get('url','')):
            item['url']=''
            if k in history: history[k]['latest_result']='unconfirmed'
    save(state)
    logging.info('Tracker version: variant v7.5 (1 worker)')
    seen=set(); attempted=0; available=0; sold_out=0; unknown=0; excluded=0; failures=0; likely=0; invalid=0
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page(viewport={'width':1440,'height':1000})
        blocked=False
        new_ids=set(); found={}
        try:
            found=discover(page)
            new_ids=set(found)-set(listings)
            listings.update(found)
        except AccessRejected as e:
            logging.warning('%s',e); blocked=True
        save(state)
        now=time.time()
        # Reuse known variant names, including groups discovered by older versions.
        known={}
        for vid,item in catalog.items():
            g=memberships.get(vid,vid)
            if eligible(item.get('title','')):
                known.setdefault(g,[]).append(item['title'])
        def rank(k):
            group=memberships.get(k,k)
            pinned=any(memberships.get(w,w)==group for w in WATCHLIST)
            last=checked_groups.get(group,0)
            title=listings[k].get('title','')
            names=known.get(group,[])
            kind=relevance.get(group)
            if pinned: tier=0
            elif kind=='irrelevant': tier=5
            elif k in new_ids and eligible(title): tier=1
            elif kind=='priority' or any(re.search(PRIORITY,n,re.I) for n in names): tier=2
            elif kind=='licensed' or names or eligible(title): tier=3
            else: tier=4
            return tier,last
        buckets={i:[] for i in range(6)}
        for k in sorted(listings,key=rank):
            if not queue_allowed(k,listings[k],quarantine,found,now): continue
            tier,last=rank(k)
            if tier==5 and now-last<86400: continue
            buckets[tier].append(k)
        keys=list(buckets[0])
        # Interleave discovery with relevant groups; avoid starving older licensed cars.
        while any(buckets[i] for i in range(1,6)):
            for tier,quota in ((1,2),(2,3),(3,3),(4,1),(5,1)):
                keys.extend(buckets[tier][:quota]); del buckets[tier][:quota]
        logging.info('Queue: %d listings; known irrelevant groups deferred for 24h',len(keys))
        deadline=time.monotonic()+210
        for key in keys:
            if blocked or time.monotonic()>=deadline: break
            group=memberships.get(key,key)
            if group in seen or key in seen: continue
            if not queue_allowed(key,listings[key],quarantine,found,time.time()): continue
            attempted+=1
            try:
                response=page.goto(listings[key]['url'],wait_until='domcontentloaded',timeout=30000)
                status=response.status if response else None
                if status in (403,429): raise AccessRejected(f'HTTP {status}')
                if status is None or status>=500 or status==408: raise TechnicalFailure(f'HTTP {status}')
                if status!=200 or not valid_product_url(page.url):
                    requested=listings[key]['url']
                    logging.info('Listing %s rejected HTTP %s URL %s requested=%s',key,status,page.url,requested)
                    if status==200 and urlparse(page.url).hostname=='www.firstcry.com' and pid(page.url) and not valid_product_url(page.url):
                        quarantine_url(state,requested,page.url); invalid+=1; failures=0
                    else: unknown+=1
                    continue
                quarantine.pop(pid(listings[key]['url']),None)
                page.wait_for_timeout(1200)
                pin_ok=set_pin(page)
                if not valid_product_url(page.url):
                    logging.warning('Listing %s redirected after PIN: %s',key,page.url)
                    if urlparse(page.url).hostname=='www.firstcry.com' and pid(page.url):
                        quarantine_url(state,listings[key]['url'],page.url); invalid+=1
                    else: unknown+=1
                    continue
                rows=variants(page)
                if not rows:
                    # Allow a short additional wait for late-rendered thumbnails.
                    page.wait_for_timeout(700)
                    rows=variants(page)
                if not rows:
                    result=standalone(page,key)
                    if result and result['status']=='excluded':
                        relevance[key]='irrelevant'
                        excluded+=1; failures=0; continue
                    if result:
                        relevance[key]='priority' if re.search(PRIORITY,result['title'],re.I) else 'licensed'
                    old=history.setdefault(key,{})
                    old['checked']=time.time()
                    if not result:
                        old['latest_result']='unconfirmed'; unknown+=1
                        logging.info('Standalone %s unconfirmed: URL=%s requested=%s',key,page.url,listings[key]['url']); continue
                    if old.get('title') and norm(old['title'])!=norm(result['title']): old.clear()
                    old.update(title=result['title'],checked=time.time(),latest_result=result['status'])
                    catalog[key]={'title':result['title'],'url':page.url.split('?')[0]}
                    if result['status']=='likely_out_of_stock':
                        likely+=1
                        logging.info('Standalone %s LIKELY OUT OF STOCK (PIN unconfirmed) %s',key,result['title'])
                        failures=0; continue
                    if result['status']=='out_of_stock':
                        old.update(status='out_of_stock',notified=False); sold_out+=1
                    else:
                        available+=1
                        event='RESTOCK' if old.get('status')=='out_of_stock' else 'AVAILABLE'
                        old.update(status='available',confirmed=time.time())
                        if not old.get('notified'):
                            message=f"🚨 HOT WHEELS — {event}\n\n{result['title']}\n₹{result['price']}\n{result['delivery']}\nPIN {PIN} | Checkout not verified."
                            if send(message,buy_url=catalog[key]['url']):
                                old['notified']=True; state['summary_alert_pending']=True
                    logging.info('Standalone %s %s %s',key,result['status'],result['title'])
                    failures=0; continue
                group=min(rows)
                names=[r['title'] for r in rows.values() if eligible(r['title'])]
                relevance[group]=('priority' if any(re.search(PRIORITY,n,re.I) for n in names) else 'licensed') if names else 'irrelevant'
                for vid in rows: memberships[vid]=group
                memberships[key]=group
                checked_groups[group]=time.time()
                if group in seen: continue
                seen.add(group); seen.update(rows)
                logging.info('Group %s: %d variants, PIN confirmed=%s URL=%s',group,len(rows),pin_ok,page.url)
                group_url=page.url.split('?')[0]
                ordered=sorted(rows,key=lambda v:(v not in WATCHLIST,not bool(re.search(PRIORITY,rows[v]['title'],re.I))))
                for vid in ordered:
                    if time.monotonic()>=deadline: break
                    row=rows[vid]
                    if not eligible(row['title']):
                        excluded+=1; continue
                    catalog[vid]={'title':row['title'],'url':group_url}
                    old=history.setdefault(vid,{})
                    if old and (not old.get('title') or norm(old['title'])!=norm(row['title'])):
                        old.clear()
                    old['title']=row['title']; old['checked']=time.time()
                    if row['unavailable'] and pin_ok:
                        old.update(status='out_of_stock',latest_result='out_of_stock',notified=False)
                        sold_out+=1; logging.info('%s OUT OF STOCK %s',vid,row['title']); continue
                    result=None
                    if not row['unavailable'] and pin_ok:
                        try:
                            if not variants(page).get(vid,{}).get('active'):
                                loc=page.locator(f'.scrolling-wrapper .card-div img[src*="/{vid}a."]')
                                loc.first.click(timeout=3000)
                                page.wait_for_timeout(700)
                            result=verify_selected(page,vid,row)
                            if not result and time.monotonic()+6<deadline and norm(heading(page))==norm(row['title']) and not variants(page).get(vid,{}).get('active'):
                                page.locator(f'.scrolling-wrapper .card-div img[src*="/{vid}a."]').first.click(timeout=1000)
                                result=verify_selected(page,vid,row)
                        except Exception as e: logging.info('%s selection failed: %s',vid,type(e).__name__)
                    if not result:
                        old['latest_result']='unconfirmed'; unknown+=1
                        logging.info('Variant %s unconfirmed: expected=%r URL=%s',vid,row['title'],group_url); continue
                    available+=1
                    event='RESTOCK' if old.get('status')=='out_of_stock' else 'AVAILABLE'
                    old.update(status='available',latest_result='available',confirmed=time.time())
                    logging.info('%s AVAILABLE %s',vid,result['title'])
                    if not old.get('notified'):
                        label='PRIORITY CAR' if vid in WATCHLIST or re.search(PRIORITY,row['title'],re.I) else 'HOT WHEELS'
                        message=f"🚨 {label} — {event}\n\n🏎️ {result['title']}\n💰 ₹{result['price']}\n📦 {result['delivery']}\n🛒 FirstCry | PIN {PIN}\nVariant ID: {vid}\nSelect this car in the group if needed. Checkout not verified."
                        if send(message,photo=result['photo'],buy_url=group_url):
                            old['notified']=True; state['summary_alert_pending']=True
                    save(state)
                failures=0
            except AccessRejected as e:
                logging.warning('%s; stopping scan',e); blocked=True
            except Exception as e:
                failures+=1; logging.warning('Group %s technical failure: %s',key,type(e).__name__)
                if failures>=5: blocked=True
            finally:
                checked_groups[memberships.get(key,key)]=time.time()
                save(state)
                if not blocked: time.sleep(2)
        browser.close()
    logging.info('Unrelated redirects quarantined this run: %d; total quarantined URL IDs: %d',invalid,len(quarantine))
    logging.info('Likely out of stock (PIN unconfirmed): %d',likely)
    logging.info('Coverage: %d page attempts; %d available, %d out of stock, %d unconfirmed products; %d excluded by name filter',attempted,available,sold_out,unknown,excluded)
    summary,signature=stock_summary(state)
    if state.get('summary_alert_pending') or time.time()-state.get('last_summary_sent',0)>=SUMMARY_INTERVAL:
        if all([send(part,parse_mode='HTML') for part in summary]):
            state.update(summary_alert_pending=False,last_summary_signature=signature,last_summary_sent=time.time()); save(state)
    else: logging.info('Next summary due in %.0f seconds',max(0,SUMMARY_INTERVAL-(time.time()-state.get('last_summary_sent',0))))
if __name__=='__main__': main()
