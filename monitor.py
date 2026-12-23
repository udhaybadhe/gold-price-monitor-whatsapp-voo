import os, json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from decimal import Decimal
from pathlib import Path
import requests
import yfinance as yf

STATE = Path('state.json')
now = datetime.now(ZoneInfo('America/Toronto'))
if now.weekday() >= 5 or not ((9,30) <= (now.hour,now.minute) <= (16,0)):
    print('Market closed'); raise SystemExit(0)

def quote(symbol):
    data = yf.Ticker(symbol).history(period='1d', interval='1m', auto_adjust=False).dropna(subset=['Close'])
    if data.empty: raise ValueError(f'No quote: {symbol}')
    stamp = data.index[-1]
    if now-stamp > timedelta(minutes=30): raise ValueError(f'Stale quote: {symbol}')
    return Decimal(str(data.Close.iloc[-1])).quantize(Decimal('0.01')), stamp

def send_whatsapp(message):
    try:
        response = requests.get('https://api.callmebot.com/whatsapp.php', params={'phone': os.environ['WHATSAPP_PHONE'], 'apikey': os.environ['WHATSAPP_API_KEY'], 'text': message}, timeout=30)
        if not response.ok or 'message queued' not in response.text.lower():
            raise RuntimeError('WhatsApp gateway did not confirm queueing')
    except requests.RequestException:
        raise RuntimeError('WhatsApp gateway request failed') from None

state = json.loads(STATE.read_text()) if STATE.exists() else {}

def save():
    STATE.write_text(json.dumps(state, indent=2)+'\n')

def gold():
    mnt, mt = quote('MNT.TO')
    zgld, zt = quote('ZGLD.TO')
    if abs(mt-zt) > timedelta(minutes=5):
        raise ValueError('Quote timestamps differ by over 5 minutes')
    diff = mnt-zgld
    above = diff >= Decimal('0.01')
    print(f'MNT={mnt} ZGLD={zgld} Difference={diff}')
    if above and not state.get('mnt_above', False):
        send_whatsapp(f'🚨 MNT above ZGLD\nMNT: ${mnt} CAD\nZGLD: ${zgld} CAD\nDifference: +${diff}\nChecked: {now:%Y-%m-%d %H:%M} ET')
    state['mnt_above'] = above
    save()

def voo():
    today = now.date().isoformat()
    if (now.hour, now.minute) < (10, 0) or state.get('vfs_last_sent') == today:
        return
    price, stamp = quote('VOO')
    daily = yf.Ticker('VOO').history(period='10d', auto_adjust=False).dropna(subset=['Close'])
    prior = daily[daily.index.date < now.date()]
    if prior.empty:
        raise ValueError('No previous VOO close')
    previous = Decimal(str(prior.Close.iloc[-1]))
    change = (price / previous - 1) * 100
    send_whatsapp(f'📈 VOO morning update (VinFast)\nPrice: ${price} USD\nChange vs previous close: {change:+.2f}%\nQuote: {stamp.tz_convert("America/Toronto"):%Y-%m-%d %H:%M} ET')
    state['vfs_last_sent'] = today
    save()

errors = []
for monitor in (gold, voo):
    try:
        monitor()
    except Exception as exc:
        print(f'{monitor.__name__} failed: {type(exc).__name__}')
        errors.append(monitor.__name__)
if errors:
    raise SystemExit(1)
