import os, re, json, time, logging
from pathlib import Path
from urllib.parse import urljoin, urlparse
import requests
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

def discover(page):
    found={}
    raw=set()
    for source in (CATEGORY+'?sort=newarrivals', CATEGORY, CATEGORY+'?sort=bestseller'):
        try:
            page.goto(source,wait_until='domcontentloaded',timeout=20000)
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
        except Exception as e:
            logging.warning('Discovery source failed: %s',type(e).__name__)
    logging.info('Discovery totals: %d raw IDs, %d eligible IDs',len(raw),len(found))
    return found

def inspect(page,key,item):
    response=page.goto(item['url'],wait_until='domcontentloaded',timeout=30000)
    if not response or response.status!=200 or pid(page.url)!=key: return None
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
    if not headings: return None
    actual=headings[0].inner_text().strip()
    if not actual or norm(actual)!=norm(expected) or not eligible(actual): return None
    if key in WATCH_TERMS and not all(norm(term) in norm(actual) for term in WATCH_TERMS[key]): return None
    cart=any(x.is_enabled() and x.get_attribute('aria-disabled')!='true' and 'ADD TO CART' in x.inner_text().upper() for x in visible(page.locator('.add_to_cart')))
    notify=bool(visible(page.get_by_text('NOTIFY ME',exact=True)))
    if notify and not cart: return {'status':'out_of_stock'}
    if not cart or notify: return None
    pin_ok=any(x.input_value()==PIN for x in visible(page.locator('input.changepincode')))
    delivery=next((x.inner_text().strip() for x in visible(page.locator('p.charges')) if 'get it by' in x.inner_text().lower()),'')
    if not pin_ok or not delivery: return None
    prices=visible(page.locator('.mProdprice .prod-price[data-price]'))
    price=prices[0].get_attribute('data-price') if prices else 'Not available'
    return {'status':'available','title':actual,'price':price,'delivery':delivery}

def send(message):
    try:
        r=requests.post('https://api.telegram.org/bot'+os.environ['TELEGRAM_BOT_TOKEN']+'/sendMessage',json={'chat_id':os.environ['TELEGRAM_CHAT_ID'],'text':message,'disable_web_page_preview':True},timeout=15)
        return r.status_code==200 and r.json().get('ok') is True
    except Exception: logging.warning('Telegram send failed'); return False

def main():
    state=json.loads(STATE.read_text()) if STATE.exists() else {}
    catalog=state.setdefault('catalog',{})
    history=state.setdefault('history',{})
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page(viewport={'width':1440,'height':1000})
        try:
            found=discover(page); catalog.update(found); logging.info('Discovered %d candidates; tracking %d',len(found),len(catalog)); save(state)
        except Exception as e: logging.warning('Discovery failed: %s',type(e).__name__)
        page.close()
        catalog.update(WATCHLIST)
        save(state)
        priority=[k for k in catalog if k not in WATCHLIST and re.search(r'\b(?:'+PRIORITY+r')\b',catalog[k]['title'],re.I)]
        general=[k for k in catalog if k not in WATCHLIST and k not in priority]
        # Interleave rotating priority and general queues to avoid starvation.
        priority.sort(key=lambda k:history.get(k,{}).get('checked',0))
        general.sort(key=lambda k:history.get(k,{}).get('checked',0))
        keys=list(WATCHLIST)
        while priority or general:
            keys.extend(priority[:3]); del priority[:3]
            keys.extend(general[:1]); del general[:1]
        logging.info('Pinned watchlist: %s', ', '.join(WATCHLIST))
        start=time.monotonic()
        for key in keys:
            if key not in WATCHLIST and time.monotonic()-start>210: break
            item=catalog[key]; old=history.setdefault(key,{})
            page=browser.new_page(viewport={'width':1440,'height':1000})
            try: result=inspect(page,key,item)
            except Exception as e: logging.warning('%s: %s',key,type(e).__name__); result=None
            finally: page.close()
            old['checked']=time.time()
            logging.info('%s%s %s', 'WATCHLIST ' if key in WATCHLIST else '',key,result or 'unconfirmed')
            if result and result['status']=='out_of_stock': old.update(status='out_of_stock',notified=False)
            elif result and result['status']=='available' and not old.get('notified'):
                event='RESTOCK' if old.get('status')=='out_of_stock' else 'AVAILABLE'
                message=f"HOT WHEELS — {event}\n{result['title']}\nFirstCry | Rs. {result['price']}\nPIN {PIN}: {result['delivery']}\nProduct page availability; checkout not verified.\n{item['url']}"
                if send(message): old.update(status='available',notified=True)
            save(state); time.sleep(1)
        browser.close()
if __name__=='__main__': main()
