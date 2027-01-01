#!/usr/bin/env python3
"""
Garimpo Top — robô de ofertas para Telegram.
Somente biblioteca padrão do Python (sem pip install).

Fontes de ofertas:
  1) Fila manual em CSV ou JSON (ofertas.csv / ofertas.json)
  2) Feeds RSS (RSS_FEEDS, separados por vírgula)
  3) Shopee Affiliate Open API (se SHOPEE_APP_ID + SHOPEE_SECRET existirem)

Conversão de link de afiliado:
  - Amazon: acrescenta ?tag=SUA_TAG (formato oficial de associado)
  - Shopee: generateShortLink na API oficial de afiliados (se houver credencial);
            sem credencial, usa o link da fila como está
  - Mercado Livre: NÃO existe API pública de afiliados. O robô usa o link
            meli.la já gerado na fila (campo affiliate_url). Sem ele, pula a
            oferta para não postar sem comissão (a menos que
            MELI_ALLOW_PLAIN_LINK=1).

Uso:
  python3 bot.py --dry-run     # mostra o que postaria, sem enviar
  python3 bot.py --once        # posta no máximo 1 oferta e sai (GitHub Actions)
  python3 bot.py --loop        # roda 24h postando espaçado (PC/servidor)
  python3 bot.py --chat-id     # lista chats recentes do bot (achar o CHAT_ID)
"""
import argparse, csv, hashlib, html, json, os, re, sqlite3, sys, time
import urllib.parse, urllib.request, xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
TZ = ZoneInfo(os.getenv("TIMEZONE", "America/Fortaleza"))

def load_env():
    """Lê um arquivo .env simples ao lado do bot.py (sem sobrescrever o ambiente)."""
    f = BASE / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

load_env()
CFG = lambda k, d="": os.getenv(k, d).strip()
MAX_DAY = int(CFG("MAX_POSTS_PER_DAY", "20") or 20)
INTERVAL_MIN = int(CFG("POST_INTERVAL_MINUTES", "45") or 45)
LOOP_POSTS = int(CFG("LOOP_POSTS", "0") or 0); DEDUPE_DAYS = int(CFG("DEDUPE_DAYS", "7") or 7)
DB_PATH = BASE / CFG("DB_PATH", "historico.db")

@dataclass
class Offer:
    title: str
    url: str
    store: str = ""
    price: str = ""
    old_price: str = ""
    coupon: str = ""
    image: str = ""
    affiliate_url: str = ""

    @property
    def key(self):
        base = re.sub(r"[?#].*$", "", self.affiliate_url or self.url).lower()
        return hashlib.sha256(base.encode()).hexdigest()

# ---------- histórico / limite diário ----------
def db():
    con = sqlite3.connect(DB_PATH)
    con.execute("CREATE TABLE IF NOT EXISTS posts (key TEXT PRIMARY KEY, title TEXT, posted_at TEXT)")
    return con

def already_posted(con, key):
    limite = (datetime.now(TZ) - timedelta(days=DEDUPE_DAYS)).isoformat()
    return con.execute("SELECT 1 FROM posts WHERE key=? AND posted_at>=?", (key, limite)).fetchone() is not None

def posted_today(con):
    hoje = datetime.now(TZ).date().isoformat()
    return con.execute("SELECT COUNT(*) FROM posts WHERE substr(posted_at,1,10)=?", (hoje,)).fetchone()[0]

def mark_posted(con, offer):
    con.execute("INSERT OR REPLACE INTO posts VALUES (?,?,?)",
                (offer.key, offer.title, datetime.now(TZ).isoformat()))
    con.commit()

# ---------- HTTP simples ----------
def http_json(url, payload=None, headers=None, timeout=30):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers={
        "Content-Type": "application/json", "User-Agent": "GarimpoTopBot/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

# ---------- conversão de links ----------
def amazon_link(url):
    tag = CFG("AMAZON_TAG")
    if not tag:
        return url
    parts = urllib.parse.urlparse(url)
    q = dict(urllib.parse.parse_qsl(parts.query)); q["tag"] = tag
    return urllib.parse.urlunparse(parts._replace(query=urllib.parse.urlencode(q)))

def shopee_api(query):
    """Chama a Shopee Affiliate Open API com assinatura SHA256 oficial."""
    app_id, secret = CFG("SHOPEE_APP_ID"), CFG("SHOPEE_SECRET")
    payload = json.dumps({"query": query}, separators=(",", ":"))
    ts = str(int(time.time()))
    sig = hashlib.sha256(f"{app_id}{ts}{payload}{secret}".encode()).hexdigest()
    req = urllib.request.Request(
        "https://open-api.affiliate.shopee.com.br/graphql",
        data=payload.encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"SHA256 Credential={app_id}, Timestamp={ts}, Signature={sig}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def shopee_link(url):
    if not (CFG("SHOPEE_APP_ID") and CFG("SHOPEE_SECRET")):
        return url  # sem credencial da API: usa o link da fila como está
    q = 'mutation { generateShortLink(input: { originUrl: %s, subIds: ["garimpotop"] }) { shortLink } }' % json.dumps(url)
    data = shopee_api(q)
    link = (((data.get("data") or {}).get("generateShortLink") or {}).get("shortLink"))
    if not link:
        raise RuntimeError(f"Shopee não gerou link: {str(data)[:200]}")
    return link

def convert(offer):
    """Devolve o link final de afiliado, ou None para pular a oferta."""
    if offer.affiliate_url:
        return offer.affiliate_url
    host = urllib.parse.urlparse(offer.url).netloc.lower()
    if "amazon." in host:
        return amazon_link(offer.url)
    if "shopee." in host:
        return shopee_link(offer.url)
    if "mercadolivre." in host or "meli.la" in host:
        # Sem API pública: só posta com meli.la pronto, salvo liberação manual.
        return offer.url if CFG("MELI_ALLOW_PLAIN_LINK") == "1" else None
    return offer.url

# ---------- fontes ----------
def from_queue():
    offers = []
    for name in ("ofertas.csv", "reserva-verificada-2026-12-30-0633.csv", "reserva-verificada-2026-12-31-0633.csv", "ofertas.json"):
        f = BASE / name
        if not f.exists():
            continue
        rows = (list(csv.DictReader(f.open(encoding="utf-8-sig"))) if name.endswith(".csv")
                else json.loads(f.read_text(encoding="utf-8")))
        for r in rows:
            if (r.get("url") or "").strip():
                offers.append(Offer(
                    title=(r.get("title") or "Oferta").strip(), url=r["url"].strip(),
                    store=(r.get("store") or "").strip(), price=(r.get("price") or "").strip(),
                    old_price=(r.get("old_price") or "").strip(), coupon=(r.get("coupon") or "").strip(),
                    image=(r.get("image") or "").strip(), affiliate_url=(r.get("affiliate_url") or "").strip()))
    return offers

def from_rss():
    offers = []
    for feed in [u.strip() for u in CFG("RSS_FEEDS").split(",") if u.strip()]:
        try:
            req = urllib.request.Request(feed, headers={"User-Agent": "GarimpoTopBot/1.0"})
            root = ET.fromstring(urllib.request.urlopen(req, timeout=30).read())
            for item in root.iter("item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                if title and link:
                    offers.append(Offer(title=title, url=link))
        except Exception as e:
            print(f"[erro] RSS {feed}: {e}", file=sys.stderr)
    return offers

def from_shopee():
    if not (CFG("SHOPEE_APP_ID") and CFG("SHOPEE_SECRET")):
        return []
    keyword = CFG("SHOPEE_KEYWORD", "oferta")
    limit = int(CFG("SHOPEE_LIMIT", "20") or 20)
    q = """{ productOfferV2(keyword: %s, listType: 1, sortType: 5, page: 1, limit: %d) {
      nodes { productName productLink offerLink imageUrl priceMin priceDiscountRate } } }""" % (json.dumps(keyword), limit)
    data = shopee_api(q)
    nodes = (((data.get("data") or {}).get("productOfferV2") or {}).get("nodes")) or []
    offers = []
    for n in nodes:
        price = n.get("priceMin")
        offers.append(Offer(
            title=(n.get("productName") or "Oferta Shopee")[:120],
            url=n.get("productLink") or "", store="Shopee",
            price=f"R$ {float(price):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".") if price else "",
            image=n.get("imageUrl") or "", affiliate_url=n.get("offerLink") or ""))
    return [o for o in offers if o.url]

def collect():
    offers = []
    for fonte in (from_queue, from_rss, from_shopee):
        try:
            offers += fonte()
        except Exception as e:  # uma loja falha, o robô continua
            print(f"[erro] fonte {fonte.__name__}: {e}", file=sys.stderr)
    return offers

# ---------- Telegram ----------
def parse_price(texto):
    limpo = re.sub(r"[^0-9,.]", "", texto or "")
    if not limpo:
        return None
    try:
        return float(limpo.replace(".", "").replace(",", "."))
    except ValueError:
        return None

def format_msg(offer, link):
    linhas = [f"🔥 <b>{html.escape(offer.title)}</b>"]
    if offer.store:
        linhas.append(f"🛒 {html.escape(offer.store)}")
    if offer.old_price and offer.price:
        linhas.append(f"De <s>{html.escape(offer.old_price)}</s> por <b>{html.escape(offer.price)}</b>")
        antes, agora = parse_price(offer.old_price), parse_price(offer.price)
        if antes and agora and antes > agora:
            linhas.append(f"📉 <b>{round((1 - agora / antes) * 100)}% OFF</b>")
    elif offer.price:
        linhas.append(f"💰 <b>{html.escape(offer.price)}</b>")
    if offer.coupon:
        linhas.append(f"🎟️ Cupom: <code>{html.escape(offer.coupon)}</code>")
    linhas.append("⚠️ Preço e cupom podem mudar ou expirar a qualquer momento — achou bom, garante logo.")
    return "\n".join(linhas)

def send_telegram(offer, link):
    token, chat_id = CFG("TELEGRAM_BOT_TOKEN"), CFG("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("Falta TELEGRAM_BOT_TOKEN ou TELEGRAM_CHAT_ID no .env")
    botoes = {"inline_keyboard": [[{"text": "🛍️ Ver oferta", "url": link}]]}
    if offer.image:
        payload = {"chat_id": chat_id, "photo": offer.image, "caption": format_msg(offer, link),
                   "parse_mode": "HTML", "reply_markup": botoes}
        url = f"https://api.telegram.org/bot{token}/sendPhoto"
    else:
        payload = {"chat_id": chat_id, "text": format_msg(offer, link),
                   "parse_mode": "HTML", "reply_markup": botoes, "disable_web_page_preview": False}
        url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = http_json(url, payload)
    if not resp.get("ok"):
        raise RuntimeError(f"Telegram recusou: {str(resp)[:200]}")

def show_chat_ids():
    token = CFG("TELEGRAM_BOT_TOKEN")
    if not token:
        print("Preencha TELEGRAM_BOT_TOKEN no .env primeiro."); return
    data = http_json(f"https://api.telegram.org/bot{token}/getUpdates")
    vistos = {}
    for up in data.get("result", []):
        chat = ((up.get("message") or up.get("channel_post") or {}).get("chat") or {})
        if chat.get("id"):
            vistos[chat["id"]] = chat.get("title") or chat.get("username") or chat.get("first_name") or ""
    if not vistos:
        print("Nenhum chat ainda: adicione o bot ao canal como administrador, poste algo lá e rode de novo.")
    for cid, nome in vistos.items():
        print(f"CHAT_ID={cid}  ({nome})")

# ---------- motor ----------
def post_one(dry_run=False):
    con = db()
    if posted_today(con) >= MAX_DAY:
        print(f"Limite diário atingido ({MAX_DAY}). Nada postado."); return False
    for offer in collect():
        try:
            if already_posted(con, offer.key):
                continue
            link = convert(offer)
            if not link:
                print(f"[pula] sem link de afiliado: {offer.title[:60]}"); continue
            if dry_run:
                print("— DRY RUN, postaria:\n" + format_msg(offer, link) + f"\nLink: {link}\n")
                return True
            send_telegram(offer, link)
            mark_posted(con, offer)
            print(f"[ok] postado ({posted_today(con)}/{MAX_DAY} hoje): {offer.title[:60]}")
            return True
        except Exception as e:  # oferta ruim não trava o robô
            print(f"[erro] {offer.title[:60]}: {e}", file=sys.stderr)
            continue
    print("Nenhuma oferta nova para postar agora.")
    return False

def main():
    ap = argparse.ArgumentParser(description="Garimpo Top — robô de ofertas Telegram")
    ap.add_argument("--once", action="store_true", help="posta no máximo 1 oferta e sai")
    ap.add_argument("--loop", action="store_true", help="roda 24h, espaçando as postagens")
    ap.add_argument("--dry-run", action="store_true", help="só mostra, não envia")
    ap.add_argument("--chat-id", action="store_true", help="lista os CHAT_ID recentes do bot")
    args = ap.parse_args(); posted = 0  # postagens desta sessao --loop
    if args.chat_id:
        show_chat_ids(); return
    if args.loop and not args.dry_run:
        print(f"Rodando em loop, limite da sessao LOOP_POSTS={LOOP_POSTS} (0=sem limite): até {MAX_DAY}/dia, 1 a cada {INTERVAL_MIN} min. Ctrl+C para parar.")
        while True:
            try:
                posted += 1 if post_one() else 0
            except Exception as e:
                print(f"[erro geral] {e}", file=sys.stderr)
            (print(f"Sessao concluida: {posted} postagens (LOOP_POSTS={LOOP_POSTS}). Encerrando para salvar o historico."), sys.exit(0)) if LOOP_POSTS and posted >= LOOP_POSTS else time.sleep(INTERVAL_MIN * 60)
    else:
        post_one(dry_run=args.dry_run)

if __name__ == "__main__":
    main()
