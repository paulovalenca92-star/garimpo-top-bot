#!/usr/bin/env python3
"""Configura o canal Garimpo Top: foto nova, boas-vindas e fixar.

Uso (GitHub Actions, manual): python3 boas_vindas.py
Precisa de TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID no ambiente e dos
arquivos logo-garimpo-top.jpg e banner-garimpo-top.jpg ao lado.
"""
import json, os, sys, urllib.request, uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "@garimpotop")

BOAS_VINDAS = """👋 <b>Bem-vindo ao Garimpo Top!</b>

Aqui eu garimpo oferta boa de verdade pra você economizar: eletrônicos, casa e cozinha, informática, beleza, ferramentas, acessórios de carro, moda, utilidades e os produtos que estão bombando.

🛒 Todo dia tem achadinhos e cupons do Mercado Livre, Shopee e Amazon, com preço conferido antes de postar.
🎟️ Cupom só aparece aqui se estiver valendo de verdade.
⚠️ Preço e estoque podem mudar a qualquer momento — achou bom, garante logo.

Os links podem ser de afiliado: você paga o mesmo preço e ainda ajuda o canal a continuar garimpando pra você. 🤝

Ativa as notificações pra não perder as melhores! 🔔"""


def multipart(fields, file_field, file_path):
    boundary = uuid.uuid4().hex
    body = b""
    for name, value in fields.items():
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        body += f"{value}\r\n".encode()
    body += f"--{boundary}\r\n".encode()
    body += (
        f'Content-Disposition: form-data; name="{file_field}"; '
        f'filename="{file_path.name}"\r\n'
    ).encode()
    body += b"Content-Type: image/jpeg\r\n\r\n"
    body += file_path.read_bytes() + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def call(method, fields, file_field=None, file_path=None):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    if file_field:
        body, content_type = multipart(fields, file_field, file_path)
    else:
        body = json.dumps(fields).encode()
        content_type = "application/json"
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": content_type}
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read())
    if not data.get("ok"):
        raise RuntimeError(f"{method} recusado: {str(data)[:300]}")
    return data["result"]


def main():
    if not TOKEN:
        print("Falta TELEGRAM_BOT_TOKEN no ambiente.", file=sys.stderr)
        return 1
    logo = BASE / "logo-garimpo-top.jpg"
    banner = BASE / "banner-garimpo-top.jpg"
    call("setChatPhoto", {"chat_id": CHAT_ID}, "photo", logo)
    print("[ok] foto do canal atualizada")
    msg = call(
        "sendPhoto",
        {"chat_id": CHAT_ID, "caption": BOAS_VINDAS, "parse_mode": "HTML"},
        "photo",
        banner,
    )
    print(f"[ok] boas-vindas publicada (mensagem {msg['message_id']})")
    call(
        "pinChatMessage",
        {
            "chat_id": CHAT_ID,
            "message_id": msg["message_id"],
            "disable_notification": True,
        },
    )
    print("[ok] boas-vindas fixada")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
