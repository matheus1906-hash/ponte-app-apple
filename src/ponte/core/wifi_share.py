"""Troca de arquivos pelo Wi‑Fi, sem app no iPhone: o Safari abre uma página do PC.

Por que existe: o iOS não libera pelo cabo os arquivos do app "Arquivos"
("No meu iPhone", iCloud Drive, downloads do Safari, anexos salvos). Pela
página, o seletor de arquivos do próprio iPhone dá acesso a tudo isso.

Segurança:
* endereço com um token aleatório de 128 bits; sem ele, tudo responde 404;
* escuta só no endereço da rede escolhida (não em todas as placas de rede);
* trava no primeiro aparelho que abrir a página: outros IPs recebem 403, mesmo com o link;
* desliga sozinho após um período sem uso (controlado pela janela);
* o servidor só fica ligado enquanto a janela "Wi‑Fi" estiver aberta;
* nomes recebidos são sanitizados e gravados de forma atômica na pasta escolhida;
* sem limite de tamanho; só recusa se o arquivo não couber no disco (com folga);
* cabeçalhos que impedem cache e execução de conteúdo.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import os
import secrets
import shutil
import socket
import threading
import time
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from ponte.core.paths import safe_local_name, unique_local_path

log = logging.getLogger(__name__)

DEFAULT_PORTS = (8765, 8766, 8767, 0)
CHUNK = 1024 * 1024
MAX_UPLOAD: int | None = None  # sem limite de tamanho: o único limite é o espaço livre no disco
DISK_MARGIN = 256 * 1024 * 1024  # deixa 256 MB livres para o sistema não travar

EventCallback = Callable[[str, dict], None]


def lan_addresses() -> list[str]:
    """IPs desta máquina na rede local, o mais provável primeiro."""
    found: list[str] = []
    try:  # descobre a interface da rota padrão (não envia nenhum pacote)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            found.append(s.getsockname()[0])
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0])
            if ip not in found:
                found.append(ip)
    except OSError:
        pass

    def rank(ip: str) -> int:
        if ip.startswith("192.168."):
            return 0
        if ip.startswith("10.") or ip.startswith("172."):
            return 1
        if ip.startswith("127.") or ip.startswith("169.254."):
            return 9
        return 5

    found = [ip for ip in found if not ip.startswith("127.")] or ["127.0.0.1"]
    return sorted(found, key=rank)


class ShareServer:
    def __init__(self, inbox: Path, on_event: EventCallback | None = None,
                 ports: tuple[int, ...] = DEFAULT_PORTS, max_upload: int | None = MAX_UPLOAD,
                 bind: str = "0.0.0.0", token: str | None = None, lock_to_first_client: bool = True) -> None:
        self.inbox = Path(inbox)
        self.token = token or secrets.token_urlsafe(16)
        self.lock_to_first_client = lock_to_first_client
        self.client_ip: str | None = None
        self.last_activity = time.monotonic()
        self.on_event = on_event or (lambda kind, data: None)
        self.max_upload = max_upload
        self.shared: dict[str, Path] = {}
        self._shared_lock = threading.Lock()
        self._lock = threading.Lock()  # cada pedido roda numa thread: protege a trava de aparelho e os nomes
        self._ports = ports
        self._bind = bind
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # -- ciclo de vida ----------------------------------------------------------
    def start(self) -> None:
        handler = _make_handler(self)
        last_error: OSError | None = None
        for port in self._ports:
            try:
                self._httpd = ThreadingHTTPServer((self._bind, port), handler)
                break
            except OSError as exc:
                last_error = exc
        if self._httpd is None:
            raise OSError(f"Não foi possível abrir uma porta de rede: {last_error}")
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, name="ponte-wifi", daemon=True)
        self._thread.start()
        log.info("Compartilhamento Wi‑Fi ativo na porta %s", self.port)

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None
            log.info("Compartilhamento Wi‑Fi encerrado")

    @property
    def running(self) -> bool:
        return self._httpd is not None

    @property
    def port(self) -> int:
        return self._httpd.server_address[1] if self._httpd else 0

    def url(self, host: str | None = None) -> str:
        return f"http://{host or lan_addresses()[0]}:{self.port}/{self.token}/"

    # -- arquivos oferecidos ao iPhone -------------------------------------------
    def share(self, path: Path) -> str:
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(path)
        fid = uuid.uuid4().hex[:12]
        with self._shared_lock:
            self.shared[fid] = path
        return fid

    def unshare(self, fid: str) -> None:
        with self._shared_lock:
            self.shared.pop(fid, None)

    def shared_list(self) -> list[dict]:
        with self._shared_lock:
            items = list(self.shared.items())
        out = []
        for fid, p in items:
            try:
                out.append({"id": fid, "name": p.name, "size": p.stat().st_size})
            except OSError:
                continue
        return out

    def check_token(self, candidate: str) -> bool:
        return hmac.compare_digest(candidate.encode(), self.token.encode())

    def allow_new_client(self) -> None:
        """Libera a página para outro aparelho (o próximo que abrir fica travado)."""
        self.client_ip = None

    def admit(self, ip: str) -> bool:
        """Primeiro aparelho com o token fica dono da sessão; os demais são recusados."""
        self.last_activity = time.monotonic()
        if not self.lock_to_first_client:
            return True
        with self._lock:
            first = self.client_ip is None
            if first:
                self.client_ip = ip
            admitted = ip == self.client_ip
        if first:
            self.on_event("client", {"ip": ip})
        return admitted


def _make_handler(server: ShareServer) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "Ponte"
        sys_version = ""
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: object) -> None:  # silencioso
            log.debug("wifi %s - " + fmt, self.client_address[0], *args)

        # -- utilidades ------------------------------------------------------
        def _route(self) -> tuple[list[str], dict[str, list[str]]] | None:
            parts = urlsplit(self.path)
            segs = [unquote(s) for s in parts.path.split("/") if s]
            if not segs or not server.check_token(segs[0]):
                time.sleep(0.2)  # atrasa tentativas de adivinhar o token
                self._send(404, b"Not found", "text/plain")
                return None
            ip = self.client_address[0]
            if not server.admit(ip):
                server.on_event("blocked", {"ip": ip})
                self._send(403, "Esta página já está em uso por outro aparelho.".encode(), "text/plain; charset=utf-8")
                return None
            return segs[1:], parse_qs(parts.query)

        def _send(self, code: int, body: bytes, ctype: str, extra: dict[str, str] | None = None) -> None:
            if code >= 400:
                self.close_connection = True  # corpo pode não ter sido lido
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self._security_headers()
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _security_headers(self) -> None:
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")

        def _json(self, code: int, data: object) -> None:
            self._send(code, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        # -- GET ---------------------------------------------------------------
        def do_GET(self) -> None:  # noqa: N802
            routed = self._route()
            if routed is None:
                return
            segs, _ = routed
            if not segs:
                body = PAGE.replace("{{TOKEN}}", html.escape(server.token)).encode()
                self._send(200, body, "text/html; charset=utf-8",
                           {"Content-Security-Policy": "default-src 'self'; style-src 'unsafe-inline'; "
                                                       "script-src 'unsafe-inline'; img-src data:"})
                return
            if segs == ["api", "files"]:
                self._json(200, server.shared_list())
                return
            if len(segs) == 2 and segs[0] == "f":
                with server._shared_lock:
                    path = server.shared.get(segs[1])
                if path is None or not path.is_file():
                    self._send(404, b"Arquivo indisponivel", "text/plain")
                    return
                self._stream_file(path)
                return
            self._send(404, b"Not found", "text/plain")

        def _stream_file(self, path: Path) -> None:
            size = path.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(path.name)}")
            self._security_headers()
            self.end_headers()
            sent = 0
            with path.open("rb") as fh:
                while chunk := fh.read(CHUNK):
                    self.wfile.write(chunk)
                    sent += len(chunk)
            server.on_event("sent", {"name": path.name, "size": sent})

        # -- PUT (upload do iPhone) ------------------------------------------------
        def do_PUT(self) -> None:  # noqa: N802
            routed = self._route()
            if routed is None:
                return
            segs, query = routed
            if segs != ["upload"]:
                self._send(404, b"Not found", "text/plain")
                return
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self._send(411, b"Content-Length obrigatorio", "text/plain")
                return
            if length < 0 or (server.max_upload is not None and length > server.max_upload):
                self._send(413, b"Arquivo grande demais", "text/plain")
                return
            raw_name = (query.get("name") or ["arquivo"])[0]
            name = safe_local_name(os.path.basename(raw_name.replace("\\", "/")) or "arquivo")
            server.inbox.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(server.inbox).free
            if length + DISK_MARGIN > free:
                server.on_event("no_space", {"name": name, "size": length, "free": free})
                self._send(507, f"Sem espaco no PC: o arquivo tem {length} bytes e ha {free} livres".encode(),
                           "text/plain")
                return
            tmp = server.inbox / f".ponte-{uuid.uuid4().hex[:12]}.part"
            received = 0
            last = 0.0
            try:
                with open(tmp, "xb") as fh:
                    while received < length:
                        chunk = self.rfile.read(min(CHUNK, length - received))
                        if not chunk:
                            raise ConnectionError("conexão interrompida")
                        fh.write(chunk)
                        received += len(chunk)
                        now = time.monotonic()
                        server.last_activity = now  # upload longo não conta como "parado"
                        if now - last > 0.2:
                            last = now
                            server.on_event("receiving", {"name": name, "done": received, "total": length})
                with server._lock:  # dois envios com o mesmo nome não podem escolher o mesmo destino
                    final = unique_local_path(server.inbox / name)
                    os.replace(tmp, final)
            except BaseException as exc:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                log.info("Upload de %s interrompido em %s bytes: %s", name, received, exc)
                self.close_connection = True
                server.on_event("failed", {"name": name})
                try:
                    self._send(500, b"Falha ao gravar no PC", "text/plain")
                except OSError:
                    pass  # foi o iPhone que saiu: não há quem avisar
                return
            server.on_event("received", {"name": final.name, "path": str(final), "size": received})
            self._json(200, {"name": final.name, "size": received})

    return Handler


PAGE = """<!doctype html>
<html lang="pt-br"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="color-scheme" content="dark light"><title>Ponte</title>
<style>
:root{--bg:#0f1115;--card:#1a1e25;--line:#2a2f3a;--text:#e8eaf0;--muted:#8b93a7;--accent:#0a84ff;--ok:#30d158;--bad:#ff453a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:16px -apple-system,system-ui,sans-serif;
padding:max(20px,env(safe-area-inset-top)) 16px 40px}
h1{font-size:28px;margin:6px 0 2px}p.sub{color:var(--muted);margin:0 0 20px}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:18px;margin-bottom:16px}
h2{font-size:17px;margin:0 0 12px}
label.btn,button{display:block;width:100%;text-align:center;background:var(--accent);color:#fff;border:0;border-radius:14px;
padding:15px;font-size:17px;font-weight:600}
input[type=file]{display:none}
.item{display:flex;align-items:center;gap:10px;padding:10px 0;border-top:1px solid var(--line)}
.item:first-child{border-top:0}.name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.meta{color:var(--muted);font-size:13px}.bar{height:6px;background:#2b313d;border-radius:3px;overflow:hidden;margin-top:6px}
.bar i{display:block;height:100%;width:0;background:var(--accent);transition:width .2s}
.ok{color:var(--ok)}.bad{color:var(--bad)}a.dl{color:var(--accent);text-decoration:none;font-weight:600}
.empty{color:var(--muted);font-size:14px}
</style></head><body>
<h1>Ponte</h1><p class="sub">Envie arquivos do celular para o computador, ou baixe o que o PC compartilhou.</p>
<div class="card"><h2>Enviar para o computador</h2>
<label class="btn" for="pick">Escolher arquivos</label><input id="pick" type="file" multiple>
<p class="meta" style="margin:10px 0 0">Dica: no iPhone, “Escolher arquivo” abre o app Arquivos (zip, PDF, iCloud Drive…) e “Fototeca” abre as fotos. No Android, escolha entre fotos e arquivos. Sem limite de tamanho — arquivos grandes só demoram mais; mantenha esta página aberta e a tela ligada.</p>
<div id="up"></div></div>
<div class="card"><h2>Do computador para o celular</h2><div id="down" class="empty">Carregando…</div></div>
<script>
const base=location.pathname.endsWith('/')?location.pathname:location.pathname+'/';
const fmt=n=>n<1024?n+' B':n<1048576?(n/1024).toFixed(1)+' KB':n<1073741824?(n/1048576).toFixed(1)+' MB':(n/1073741824).toFixed(2)+' GB';
const esc=s=>s.replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const up=document.getElementById('up');let queue=Promise.resolve();
document.getElementById('pick').addEventListener('change',e=>{for(const f of e.target.files){const row=document.createElement('div');
row.className='item';row.innerHTML='<div class="name">'+esc(f.name)+'<div class="meta">'+fmt(f.size)+'</div><div class="bar"><i></i></div></div><span class="meta">na fila</span>';
up.prepend(row);queue=queue.then(()=>send(f,row));}e.target.value='';});
function send(f,row){return new Promise(res=>{const x=new XMLHttpRequest();const bar=row.querySelector('i'),st=row.lastChild;
x.open('PUT',base+'upload?name='+encodeURIComponent(f.name));
x.upload.onprogress=ev=>{if(ev.lengthComputable){bar.style.width=(ev.loaded/ev.total*100)+'%';st.textContent=Math.round(ev.loaded/ev.total*100)+'%';}};
x.onload=()=>{if(x.status==200){bar.style.width='100%';st.textContent='✓';st.className='ok';}else if(x.status==507){st.textContent='sem espaço no PC';st.className='bad';}else{st.textContent='erro';st.className='bad';}res();};
x.onerror=()=>{st.textContent='falhou';st.className='bad';res();};st.textContent='0%';x.send(f);});}
async function load(){try{const r=await fetch(base+'api/files',{cache:'no-store'});const files=await r.json();const d=document.getElementById('down');
if(!files.length){d.className='empty';d.textContent='Nada compartilhado ainda. No PC, use “Adicionar arquivos”.';return;}
d.className='';d.innerHTML=files.map(f=>'<div class="item"><div class="name">'+esc(f.name)+'<div class="meta">'+fmt(f.size)+
'</div></div><a class="dl" href="'+base+'f/'+f.id+'" download>Baixar</a></div>').join('');}catch(e){}}
load();setInterval(load,4000);
</script></body></html>
"""
