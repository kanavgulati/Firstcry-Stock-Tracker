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
BRANDS = r'nissan|skyline|gt[ -]?r|porsche|bmw|pagani|ferrari|lamborghini|mclaren|mercedes|audi|toyota|honda|mazda|bugatti|koenigsegg|ford|aston martin|chevrolet|chevy|dodge|pontiac|cadillac|buick|plymouth|volkswagen|vw|subaru|mitsubishi|lotus|jaguar|land rover|range rover|jeep|renault|peugeot|fiat|alfa romeo|maserati|volvo|tesla|hyundai|kia|acura|lexus|datsun|lancia|mini cooper|gmc|ram|bentley|rolls royce|rimac|mcmurtry|polestar|rivian|holden|suzuki|isuzu|delorean|hummer|mercury|lincoln|chrysler|saleen|shelby|corvette|mustang|camaro|viper|nsx|supra|amg|mercedes[ -]benz|aston[ -]martin|rolls[ -]royce|mclaren|mc[ -]murtry|koenigsegg|koenigseg|lamborgini|porshe|porche|ferarri|ferrari|nismo|skoda|cupra|opel|vauxhall|saab|triumph|abarth|alpine|citroen|citroën|proton|perodua|tata|mahindra|lucid|hennessey|ssc|vector|de tomaso|detomaso|pininfarina|gordon murray|brabham|williams racing|red bull racing|haas f1|racing bulls|kick sauber'
WATCHLIST = {
    '25045161': {'title': 'Nissan Skyline GT-R BNR34 Black', 'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-nissan-skyline-gt-rbnr34-die-cast-car-from-hw-j-importss-series-199-250-black/25045161/product-detail'},
    '25045656': {'title': 'Porsche 911 GT3 RS Cyan', 'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-porsche-911-gt3-rs-die-cast-model-cyan/25045656/product-detail'},
    '25045642': {'title': 'McLaren F1 Royal Blue', 'url': 'https://www.firstcry.com/hot-wheels/hot-wheels-mclaren-f1hw-fan-driven-series-die-cast-mode-royal-blue/25045642/product-detail'},
}
PRIORITY = r'nissan|skyline|gt[ -]?r|porsche|porshe|porche|bmw|pagani|ferrari|ferarri|lamborghini|lamborgini|mclaren|bugatti|koenigsegg|mercedes|supra|nsx'
WATCH_TERMS = {'25045161': ('nissan','skyline','black'), '25045656': ('porsche','911','gt3','cyan'), '25045642': ('mclaren','f1','blue')}
logging.basicConfig(level=logging.INFO, format='%(levelname)s %(message)s')
def norm(s): return re.sub(r'[^a-z0-9]', '', s.lower())
def pid(url):
    m = re.search(r'/(\d+)/product-detail', urlparse(url).path)
    return m.group(1) if m else None

def eligible(title):
    return bool(re.search(r'\b(?:'+BRANDS+r')\b',title,re.I)) and not re.search(r'\b(?:combo|bundle|assorted|assortment|random|mystery|track set|color may vary|colour may vary|pack of|\d+[ -]pack|multipack|multi-pack)\b',title,re.I)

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
                if eligible(title):
                    if key not in found: count+=1
                    found[key]={'url':url,'title':title}
            logging.info('Discovery %s: %d additional eligible IDs',source,count)
        except AccessRejected:
            raise
        except Exception as e:
            logging.warning('Discovery source failed: %s',type(e).__name__)
    logging.info('Discovery totals: %d raw IDs, %d eligible IDs',len(raw),len(found))
    return found

def unconfirmed(key, reason):
    logging.info('%s verification: %s', key, reason)
    return None

def inspect(page,key,item):
    response=page.goto(item['url'],wait_until='domcontentloaded',timeout=30000)
    status = response.status if response else None
    if status in (403, 429):
        raise AccessRejected(f'HTTP {status}; final URL={page.url.split(chr(63))[0]}')
    if status is None or status >= 500 or status == 408:
        raise TechnicalFailure(f'HTTP {status}; final URL={page.url.split(chr(63))[0]}')
    if status != 200:
        return unconfirmed(key, f'HTTP {status}; final URL={page.url.split(chr(63))[0]}')
    if pid(page.url)!=key:
        return unconfirmed(key, f'URL identity mismatch: expected {key}, got {pid(page.url)}; URL={page.url.split(chr(63))[0]}')
    page.wait_for_timeout(1200)
    for field in visible(page.locator('input.pin_in'))[:1]:
        field.fill(PIN)
        buttons=visible(page.locator('#pinSubmit'))
        if buttons: buttons[0].click(timeout=3000)
        else: field.press('Enter')
        page.wait_for_timeout(1200)
    for field in visible(page.locator('input.changepincode'))[:1]:
        if field.input_value()!=PIN:
            field.fill(PIN); buttons=visible(page.locator('.changepin'))
            if buttons: buttons[0].click(timeout=3000); page.wait_for_timeout(1200)
    # Compare rendered product heading to the requested listing, not just browser title.
    expected=page.title().split(' for (')[0].split(' Online India')[0]
    headings=visible(page.locator('h1'))
    if not headings: return unconfirmed(key, 'missing visible heading')
    actual=headings[0].inner_text().strip()
    if not actual or norm(actual)!=norm(expected) or not eligible(actual): return unconfirmed(key, 'heading/title mismatch or ineligible')
    if key in WATCH_TERMS and not all(norm(term) in norm(actual) for term in WATCH_TERMS[key]): return unconfirmed(key, 'watchlist identity mismatch')
    cart=any(x.is_enabled() and x.get_attribute('aria-disabled')!='true' and 'ADD TO CART' in x.inner_text().upper() for x in visible(page.locator('.add_to_cart')))
    notify=bool(visible(page.get_by_text('NOTIFY ME',exact=True)))
    if notify and not cart: return {'status':'out_of_stock'}
    if not cart or notify: return unconfirmed(key, f'cart={cart}, notify={notify}')
    pin_ok=any(x.input_value()==PIN for x in visible(page.locator('input.changepincode')))
    delivery=next((x.inner_text().strip() for x in visible(page.locator('p.charges')) if 'get it by' in x.inner_text().lower()),'')
    if not pin_ok or not delivery: return unconfirmed(key, f'pin={pin_ok}, delivery={bool(delivery)}')
    prices=visible(page.locator('.mProdprice .prod-price[data-price]'))
    price=prices[0].get_attribute('data-price') if prices else 'Not available'
    # Use only product-specific structured image metadata with matching SKU and name.
    photo = None
    try:
        for raw in page.locator('script[type="application/ld+json"]').all_text_contents():
            try: data = json.loads(raw)
            except (ValueError, TypeError): continue
            stack = [data]
            while stack:
                node = stack.pop()
                if isinstance(node, list): stack.extend(node); continue
                if not isinstance(node, dict): continue
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
                if 'Product' not in node.get('@type', []): continue
                identity = str(node.get('sku', '')) == key or pid(str(node.get('url', ''))) == key
                if not identity or norm(str(node.get('name', ''))) != norm(actual): continue
                images = node.get('image', [])
                if not isinstance(images, list): images = [images]
                for candidate in images:
                    if isinstance(candidate, dict): candidate = candidate.get('url') or candidate.get('contentUrl')
                    if not isinstance(candidate, str): continue
                    candidate = urljoin(page.url, candidate)
                    if urlparse(candidate).scheme == 'https': photo = candidate; break
                if photo: break
            if photo: break
    except Exception: logging.info('Product photo unavailable for %s', key)
    return {'status':'available','title':actual,'price':price,'delivery':delivery,'photo':photo}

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
            if urlparse(url).hostname == 'www.firstcry.com' and urlparse(url).scheme == 'https':
                name = f'<a href="{html.escape(url, quote=True)}">{name}</a>'
            stamp = datetime.fromtimestamp(confirmed, timezone(timedelta(hours=5, minutes=30))).strftime('%d %b %H:%M IST') if confirmed else 'time unknown'
            line = f'{i}. {name} — {stamp}'
            if sum(len(x)+1 for x in lines)+len(line)>3500:
                lines.append('… Additional entries omitted.'); break
            lines.append(line)
        lines.append('')
        signature.append(sorted(group.keys()))
    lines.append('Product page stock only; checkout not verified. Recent = within 20 minutes, with no subsequent unconfirmed check.')
    return '\n'.join(lines), signature

def scan_worker(tasks, results, deadline):
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(headless=True)
            context=browser.new_context(viewport={'width':1440,'height':1000})
            page=context.new_page()
            try:
                failures = 0
                while time.monotonic()<deadline:
                    try: key,item=tasks.get_nowait()
                    except Empty: break
                    technical_failure = False
                    try: result=inspect(page,key,item)
                    except AccessRejected as e:
                        logging.warning('%s: %s; ending scan', key, e)
                        results.put((key,None,time.time()))
                        break
                    except TechnicalFailure as e:
                        logging.warning('%s technical failure: %s',key,e); result=None
                        technical_failure = True
                    except Exception as e:
                        logging.warning('%s check failed: %s',key,type(e).__name__); result=None
                        technical_failure = True
                        if page.is_closed(): page=context.new_page()
                    results.put((key,result,time.time()))
                    failures = failures + 1 if technical_failure else 0
                    if failures >= 5:
                        logging.warning('Five consecutive technical failures; ending scan')
                        break
                    time.sleep(2)
            finally: browser.close()
    except Exception as e: logging.warning('Worker failed: %s',type(e).__name__)

def main():
    state=json.loads(STATE.read_text()) if STATE.exists() else {}
    catalog=state.setdefault('catalog',{})
    history=state.setdefault('history',{})
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page(viewport={'width':1440,'height':1000})
        blocked=False
        try:
            found=discover(page); catalog.update(found); logging.info('Discovered %d candidates; tracking %d',len(found),len(catalog)); save(state)
        except AccessRejected as e:
            blocked=True
            logging.warning('%s',e)
        except Exception as e: logging.warning('Discovery failed: %s',type(e).__name__)
        page.close()
        catalog.update(WATCHLIST)
        save(state)
        browser.close()
        priority=[k for k in catalog if k not in WATCHLIST and re.search(r'\b(?:'+PRIORITY+r')\b',catalog[k]['title'],re.I)]
        general=[k for k in catalog if k not in WATCHLIST and k not in priority]
        # Interleave rotating priority and general queues to avoid starvation.
        priority.sort(key=lambda k:history.get(k,{}).get('checked',0))
        general.sort(key=lambda k:history.get(k,{}).get('checked',0))
        keys=list(WATCHLIST)
        # Recheck recently available and older last-known available cars first,
        # but cap this queue so discovery checks still get time.
        recheck=sorted((k for k in catalog if k not in WATCHLIST and history.get(k,{}).get('status')=='available'), key=lambda k:history[k].get('checked',0))[:8]
        new_keys=sorted((k for k in catalog if k not in WATCHLIST and not history.get(k,{}).get("checked")), key=lambda k: k not in priority)[:12]
        keys.extend(new_keys)
        keys.extend(k for k in recheck if k not in new_keys)
        priority=[k for k in priority if k not in recheck and k not in new_keys]
        general=[k for k in general if k not in recheck and k not in new_keys]
        while priority or general:
            keys.extend(priority[:3]); del priority[:3]
            keys.extend(general[:1]); del general[:1]
        logging.info('Tracker version: conservative v6.1 (1 worker)')
        logging.info('Pinned watchlist: %s', ', '.join(WATCHLIST))
        tasks, results=Queue(), Queue()
        for key in keys: tasks.put((key,catalog[key]))
        deadline=time.monotonic()+210
        workers=[threading.Thread(target=scan_worker,args=(tasks,results,deadline)) for _ in range(0 if blocked else 1)]
        for worker in workers: worker.start()
        checked=0
        available=0
        sold_out=0
        while any(worker.is_alive() for worker in workers) or not results.empty():
            try: key,result,checked_at=results.get(timeout=0.5)
            except Empty: continue
            item=catalog[key]; old=history.setdefault(key,{})
            old['checked']=checked_at
            checked+=1
            old['latest_result']=result['status'] if result else 'unconfirmed'
            logging.info('%s%s %s', 'WATCHLIST ' if key in WATCHLIST else '',key,result or 'unconfirmed')
            if result and result['status']=='out_of_stock':
                sold_out+=1
                old.update(status='out_of_stock',notified=False)
            elif result and result['status']=='available':
                available+=1
                event='RESTOCK' if old.get('status')=='out_of_stock' else 'AVAILABLE'
                old.update(status='available',title=result['title'],confirmed=time.time())
                if not old.get('notified'):
                    priority_label = 'PRIORITY CAR' if key in WATCHLIST or re.search(r'\b(?:'+PRIORITY+r')\b', result['title'], re.I) else 'HOT WHEELS'
                    message=f"🚨 {priority_label} — {event}\n\n🏎️ {result['title']}\n💰 ₹{result['price']}\n📦 {result['delivery']}\n🛒 FirstCry | PIN {PIN}\n\nProduct page availability; checkout not verified."
                    if send(message, photo=result.get('photo'), buy_url=item['url']):
                        old['notified']=True
                        state['summary_alert_pending']=True
            save(state)
        for worker in workers: worker.join()
        logging.info("Coverage: %s/%s attempted; %s verified (%s available, %s out of stock); %s unconfirmed; %s not attempted",checked,len(keys),available+sold_out,available,sold_out,checked-available-sold_out,len(keys)-checked)
        summary, signature=stock_summary(state)
        if state.get('summary_alert_pending', False) or time.time()-state.get('last_summary_sent',0)>=SUMMARY_INTERVAL:
            if send(summary, parse_mode="HTML"):
                state['summary_pending']=False
                state['summary_alert_pending']=False
                state['last_summary_signature']=signature
                state['last_summary_sent']=time.time()
                save(state)
        else: logging.info("Next summary due in %.0f seconds", max(0,SUMMARY_INTERVAL-(time.time()-state.get("last_summary_sent",0))))
if __name__=='__main__': main()
