"""Correcao 2026-12-30: nao repetir produto em 7 dias, misturar plataformas,
salvar historico a cada postagem e pausar quando a fila acabar."""
import hashlib, re, subprocess, sys, unicodedata
from datetime import datetime, timedelta, timezone
import bot

BLOQUEADOS = {"kit organizadores 14 multiuso gavetas empilhavel"}  # ja postado no canal

def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()

def chave_produto(offer):
    return hashlib.sha256(norm(offer.title).encode()).hexdigest()

def ja_postado(con, offer):
    corte = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    for k in (chave_produto(offer), offer.key):
        if con.execute("SELECT 1 FROM posts WHERE key=? AND posted_at>=?", (k, corte)).fetchone():
            return True
    return False

def salvar_historico_git():
    if bot.CFG("SAVE_HISTORY_GIT") != "1":
        return
    try:
        subprocess.run(["git", "add", "historico.db"], check=False, timeout=30)
        if subprocess.run(["git", "diff", "--cached", "--quiet"], timeout=30).returncode == 0:
            return
        subprocess.run(["git", "commit", "-m", "historico do robo"], check=False, timeout=30)
        if subprocess.run(["git", "push", "origin", "HEAD:main"], timeout=60).returncode != 0:
            subprocess.run(["git", "pull", "--rebase", "origin", "main"], check=False, timeout=60)
            subprocess.run(["git", "push", "origin", "HEAD:main"], check=False, timeout=60)
    except Exception as e:
        print(f"[aviso] nao salvou historico no git: {e}", file=sys.stderr)

def collect():
    seen, uniq = set(), []
    for o in [x for x in bot.from_queue() if "magazinevoce" not in (x.url or "") and (x.store or "").lower() != "magalu"]:  # Magalu em espera ate link de afiliado testado abrir o produto
        t = norm(o.title)
        u = (o.url or o.affiliate_url or "").split("?")[0].rstrip("/").lower()
        if t in BLOQUEADOS or t in seen or (u and u in seen):
            continue
        seen.add(t)
        if u:
            seen.add(u)
        uniq.append(o)
    groups = {}
    for o in uniq:
        groups.setdefault(o.store or "Outros", []).append(o)
    out = []
    while any(groups.values()):
        for s in list(groups):
            if groups[s]:
                out.append(groups[s].pop(0))
    return out

def post_one():
    con = bot.db()
    try:
        if 4 <= datetime.now(bot.TZ).hour < 6 or bot.posted_today(con) >= bot.MAX_DAY:
            print("Fora da janela 06:00-03:59 ou limite diario: pausando.")
            raise SystemExit(0)
        for offer in collect():
            if ja_postado(con, offer):
                continue
            link = offer.affiliate_url or bot.convert(offer.url) or offer.url
            if bot.CFG("DRY_RUN") == "1":
                print("[dry-run]", offer.store, offer.title, link)
                return True
            try:
                bot.send_telegram(offer, link)
            except Exception as e:
                print(f"[erro] {offer.title}: {e}", file=sys.stderr)
                continue
            con.execute("INSERT OR REPLACE INTO posts(key,title,posted_at) VALUES(?,?,?)",
                        (chave_produto(offer), offer.title, datetime.now(timezone.utc).isoformat()))
            con.commit()
            salvar_historico_git()
            print("Postado:", offer.store, offer.title)
            return True
        print("Fila vazia ou sem oferta nova em 7 dias: pausando (sem repetir). Avise o Paulo para repor a fila.")
        raise SystemExit(0)
    finally:
        con.close()

bot.collect = collect
bot.post_one = post_one

if __name__ == "__main__":
    bot.main()
