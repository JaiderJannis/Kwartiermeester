"""
Kwartiermeester Centrale – ontvangt wat Kwartiermeester-installaties MET TOESTEMMING delen
(gebruik, foutmeldingen, meekijken) en toont het aan de maker.

Draaien:  KMC_WACHTWOORD=… python3 centrale.py
Omgeving: KMC_WACHTWOORD (verplicht, min. 12 tekens), KMC_POORT (8099), KMC_DATA (./data),
          KMC_WEB (map met Kwartiermeesters index.html, voor meekijken), KMC_ACHTER_PROXY=1 (X-Forwarded-For vertrouwen)
Zet hem ALTIJD achter HTTPS (reverse proxy); Kwartiermeester verstuurt alleen naar https-adressen.

Enkel Python-standaardbibliotheek.
"""
import datetime
import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("centrale")
DATA = os.environ.get("KMC_DATA", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
WEB = os.environ.get("KMC_WEB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "capaciteit", "web"))
POORT = int(os.environ.get("KMC_POORT", "8099"))
WACHTWOORD = os.environ.get("KMC_WACHTWOORD", "")
ACHTER_PROXY = os.environ.get("KMC_ACHTER_PROXY") == "1"
MAX_LICHAAM = 1_500_000
TIJDVENSTER_S = 600
LIVE_VERS_S = 300
SOORTEN = ("gebruik", "fouten", "meekijken")


# ------------------------------------------------------------------ opslag
class Opslag:
    def __init__(self, pad):
        self.db = sqlite3.connect(pad, check_same_thread=False, isolation_level=None)
        self.lock = threading.Lock()
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS installatie (id TEXT PRIMARY KEY, sleutel_hash TEXT NOT NULL,
                eerst INTEGER, laatst INTEGER, versie TEXT, gebruik TEXT, gebruik_t INTEGER);
            CREATE TABLE IF NOT EXISTS fout (inst TEXT, sleutel TEXT, niveau TEXT, tekst TEXT, plek TEXT,
                aantal INTEGER, eerst INTEGER, laatst INTEGER, versie TEXT, PRIMARY KEY (inst, sleutel));
            CREATE TABLE IF NOT EXISTS live (inst TEXT PRIMARY KEY, t INTEGER, status TEXT);
        """)

    def q(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def opruimen(self):
        nu = int(time.time())
        self.q("DELETE FROM fout WHERE laatst < ?", nu - 90 * 86400)
        self.q("DELETE FROM live WHERE t < ?", nu - 86400)
        oud = [r[0] for r in self.q("SELECT id FROM installatie WHERE laatst < ?", nu - 180 * 86400)]
        for i in oud:
            self.alles_wissen(i)

    def alles_wissen(self, inst):
        self.q("DELETE FROM fout WHERE inst=?", inst)
        self.q("DELETE FROM live WHERE inst=?", inst)
        self.q("DELETE FROM installatie WHERE id=?", inst)


def geheim_laden():
    pad = os.path.join(DATA, "sessie.key")
    try:
        with open(pad, "rb") as f:
            k = f.read()
        if len(k) >= 32:
            return k
    except OSError:
        pass
    k = secrets.token_bytes(32)
    with open(pad, "wb") as f:
        f.write(k)
    os.chmod(pad, 0o600)
    return k


# ------------------------------------------------------------------ helpers
def e(x):
    return html.escape("" if x is None else str(x), quote=True)


def wanneer(t):
    if not t:
        return "–"
    d = int(time.time() - t)
    if d < 90:
        return f"{d} s geleden"
    if d < 5400:
        return f"{d // 60} min geleden"
    if d < 172800:
        return f"{d // 3600} u geleden"
    return datetime.datetime.fromtimestamp(t).strftime("%d/%m/%Y")


STIJL = """<style>
body{font:15px system-ui,sans-serif;margin:0;background:#f3f5f4;color:#17201d}
header{background:#0e5c4f;color:#fff;padding:14px 20px;display:flex;justify-content:space-between;align-items:center}
header a{color:#fff} main{padding:18px;max-width:1300px;margin:auto}
table{border-collapse:collapse;width:100%;background:#fff;border-radius:12px;overflow:hidden}
th,td{padding:8px 10px;border-bottom:1px solid #e3e8e6;text-align:left;vertical-align:top;font-size:14px}
th{background:#eaf0ee;font-weight:600} .tag{display:inline-block;background:#eaf0ee;border-radius:8px;padding:1px 7px;margin:1px;font-size:12.5px}
.k{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:16px}.k div{background:#fff;border-radius:12px;padding:12px 16px}
.k b{display:block;font-size:24px} .rood{color:#b3261e} .groen{color:#0e7a5f} code{font-size:12px}
form{max-width:320px;margin:80px auto;background:#fff;padding:24px;border-radius:14px}
input{font:inherit;padding:9px;width:100%;box-sizing:border-box;margin:8px 0} button{font:inherit;padding:9px 14px}
</style>"""


def pagina(titel, inhoud, ingelogd=True):
    kop = (f'<header><b>Kwartiermeester Centrale</b><span><a href="/">Installaties</a> · <a href="/fouten">Fouten</a>'
           f' · <a href="/uit">Afmelden</a></span></header>') if ingelogd else ""
    return (f"<!doctype html><html lang=nl><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<meta name=referrer content=no-referrer><title>{e(titel)}</title>{STIJL}</head><body>{kop}<main>{inhoud}</main></body></html>")


# ------------------------------------------------------------------ server
def maak_handler(opslag, geheim):
    pogingen = {}          # ip -> [tijden] mislukte logins
    tempo = {}             # ip -> [tijden] ontvangen berichten
    tempo_lock = threading.Lock()

    def sessie_waarde():
        t = str(int(time.time()))
        return t + "." + hmac.new(geheim, b"sessie:" + t.encode(), hashlib.sha256).hexdigest()

    def sessie_geldig(w):
        try:
            t, h = w.split(".", 1)
            goed = hmac.new(geheim, b"sessie:" + t.encode(), hashlib.sha256).hexdigest()
            return hmac.compare_digest(h, goed) and time.time() - int(t) < 7 * 86400
        except (ValueError, AttributeError):
            return False

    def live_token(inst):
        dag = datetime.date.today().isoformat()
        return hmac.new(geheim, f"live:{inst}:{dag}".encode(), hashlib.sha256).hexdigest()[:32]

    class H(BaseHTTPRequestHandler):
        server_version = "KMCentrale"
        sys_version = ""

        def log_message(self, fmt, *args):  # geen IP-adressen in het logboek
            pass

        def ip(self):
            if ACHTER_PROXY and self.headers.get("X-Forwarded-For"):
                return self.headers["X-Forwarded-For"].split(",")[0].strip()
            return self.client_address[0]

        def stuur(self, code, inhoud, soort="text/html; charset=utf-8", extra=None):
            data = inhoud if isinstance(inhoud, bytes) else inhoud.encode()
            self.send_response(code)
            self.send_header("Content-Type", soort)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            if "Content-Security-Policy" not in (extra or {}):
                self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def json(self, code, d, extra=None):
            self.stuur(code, json.dumps(d), "application/json", extra)

        def ingelogd(self):
            c = SimpleCookie(self.headers.get("Cookie", ""))
            return "kmc" in c and sessie_geldig(c["kmc"].value)

        # ---------------------------------------------- ontvangen van installaties
        def do_POST(self):
            u = urlparse(self.path)
            if u.path == "/login":
                return self.login()
            if not u.path.startswith("/api/v1/"):
                return self.json(404, {"fout": "onbekend"})
            ip, nu = self.ip(), time.time()
            with tempo_lock:
                lijst = [t for t in tempo.get(ip, []) if nu - t < 3600]
                if len(lijst) >= 400:
                    return self.json(429, {"fout": "te veel"})
                lijst.append(nu)
                tempo[ip] = lijst
            lengte = int(self.headers.get("Content-Length") or 0)
            if lengte <= 0 or lengte > MAX_LICHAAM:
                return self.json(413, {"fout": "grootte"})
            lichaam = self.rfile.read(lengte)
            sleutel = self.headers.get("X-KM-Sleutel", "")
            hand = self.headers.get("X-KM-Handtekening", "")
            if not re.fullmatch(r"[0-9a-f]{64}", sleutel) or not re.fullmatch(r"[0-9a-f]{64}", hand):
                return self.json(401, {"fout": "handtekening"})
            if not hmac.compare_digest(hmac.new(sleutel.encode(), lichaam, hashlib.sha256).hexdigest(), hand):
                return self.json(401, {"fout": "handtekening"})
            try:
                b = json.loads(lichaam)
                inst = str(b["id"])
                t = int(b["t"])
            except (ValueError, KeyError, TypeError):
                return self.json(400, {"fout": "inhoud"})
            if not re.fullmatch(r"[0-9a-f]{16}", inst) or abs(nu - t) > TIJDVENSTER_S:
                return self.json(400, {"fout": "inhoud"})
            sh = hashlib.sha256(sleutel.encode()).hexdigest()
            rij = opslag.q("SELECT sleutel_hash FROM installatie WHERE id=?", inst)
            if rij and not hmac.compare_digest(rij[0][0], sh):
                return self.json(403, {"fout": "sleutel"})
            data = b.get("data")
            soort = u.path[len("/api/v1/"):]
            if soort == "wissen":
                wat = (data or {}).get("soort")
                if rij and wat in SOORTEN:
                    if wat == "gebruik":
                        opslag.q("UPDATE installatie SET gebruik=NULL, gebruik_t=NULL, versie=NULL WHERE id=?", inst)
                    elif wat == "fouten":
                        opslag.q("DELETE FROM fout WHERE inst=?", inst)
                    else:
                        opslag.q("DELETE FROM live WHERE inst=?", inst)
                    over = opslag.q("SELECT (SELECT gebruik FROM installatie WHERE id=?) IS NOT NULL,"
                                    " (SELECT COUNT(*) FROM fout WHERE inst=?), (SELECT COUNT(*) FROM live WHERE inst=?)",
                                    inst, inst, inst)[0]
                    if not any(over):
                        opslag.alles_wissen(inst)
                return self.json(200, {"ok": True})
            if soort not in ("gebruik", "fouten", "live") or not isinstance(data, dict):
                return self.json(404, {"fout": "onbekend"})
            if not rij:
                opslag.q("INSERT INTO installatie (id, sleutel_hash, eerst, laatst) VALUES (?,?,?,?)", inst, sh, int(nu), int(nu))
            versie = str(data.get("versie") or "")[:20] or None
            opslag.q("UPDATE installatie SET laatst=?, versie=COALESCE(?, versie) WHERE id=?", int(nu), versie, inst)
            if soort == "gebruik":
                opslag.q("UPDATE installatie SET gebruik=?, gebruik_t=? WHERE id=?", json.dumps(data)[:20000], int(nu), inst)
            elif soort == "live":
                opslag.q("INSERT OR REPLACE INTO live (inst, t, status) VALUES (?,?,?)", inst, int(nu), json.dumps(data))
            else:
                for f in (data.get("fouten") or [])[:50]:
                    if not isinstance(f, dict):
                        continue
                    tekst = str(f.get("tekst") or "")[:600]
                    sl = hashlib.sha256((str(f.get("niveau")) + tekst[:200]).encode()).hexdigest()[:24]
                    opslag.q("""INSERT INTO fout (inst, sleutel, niveau, tekst, plek, aantal, eerst, laatst, versie)
                                VALUES (?,?,?,?,?,?,?,?,?)
                                ON CONFLICT(inst, sleutel) DO UPDATE SET aantal=aantal+excluded.aantal,
                                laatst=excluded.laatst, versie=excluded.versie""",
                             inst, sl, str(f.get("niveau") or "")[:10], tekst, str(f.get("plek") or "")[:400] or None,
                             max(int(f.get("aantal") or 1), 1), int(nu), int(nu), versie)
            return self.json(200, {"ok": True})

        # ---------------------------------------------- aanmelden
        def login(self):
            ip, nu = self.ip(), time.time()
            pogingen[ip] = [t for t in pogingen.get(ip, []) if nu - t < 900]
            if len(pogingen[ip]) >= 8:
                return self.stuur(429, pagina("Even wachten", "<p>Te veel pogingen. Probeer over 15 minuten opnieuw.</p>", False))
            lengte = min(int(self.headers.get("Content-Length") or 0), 4096)
            ww = parse_qs(self.rfile.read(lengte).decode(errors="replace")).get("wachtwoord", [""])[0]
            if WACHTWOORD and hmac.compare_digest(ww.encode(), WACHTWOORD.encode()):
                self.send_response(303)
                self.send_header("Location", "/")
                self.send_header("Set-Cookie", f"kmc={sessie_waarde()}; Path=/; HttpOnly; SameSite=Strict; Secure; Max-Age=604800")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            pogingen[ip].append(nu)
            time.sleep(1)
            return self.stuur(401, self.loginpagina("Wachtwoord klopt niet."))

        def loginpagina(self, melding=""):
            return pagina("Aanmelden", f"""<form method=post action=/login><h2>Kwartiermeester Centrale</h2>
                <div class=rood>{e(melding)}</div><input type=password name=wachtwoord placeholder=Wachtwoord autofocus>
                <button>Aanmelden</button></form>""", False)

        # ---------------------------------------------- pagina's voor de maker
        def do_GET(self):
            u = urlparse(self.path)
            m = re.fullmatch(r"/live/([0-9a-f]{16})/([0-9a-f]{32})/(.*)", u.path)
            if m:
                return self.live(*m.groups())
            if u.path == "/gezond":
                return self.json(200, {"ok": True})
            if not self.ingelogd():
                return self.stuur(200 if u.path == "/" else 401, self.loginpagina())
            if u.path == "/uit":
                self.send_response(303)
                self.send_header("Location", "/")
                self.send_header("Set-Cookie", "kmc=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if u.path == "/":
                return self.overzicht()
            if u.path == "/fouten":
                return self.fouten(parse_qs(u.query).get("id", [""])[0])
            m = re.fullmatch(r"/live/([0-9a-f]{16})/?", u.path)
            if m:
                self.send_response(303)
                self.send_header("Location", f"/live/{m.group(1)}/{live_token(m.group(1))}/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if u.path == "/export.json":
                rijen = opslag.q("SELECT id, eerst, laatst, versie, gebruik FROM installatie")
                return self.json(200, [{"id": r[0], "eerst": r[1], "laatst": r[2], "versie": r[3],
                                        "gebruik": json.loads(r[4]) if r[4] else None} for r in rijen])
            return self.stuur(404, pagina("Niet gevonden", "<p>Niet gevonden.</p>"))

        def overzicht(self):
            nu = time.time()
            rijen = opslag.q("""SELECT i.id, i.eerst, i.laatst, i.versie, i.gebruik, i.gebruik_t,
                    (SELECT COUNT(*) FROM fout f WHERE f.inst=i.id), (SELECT SUM(aantal) FROM fout f WHERE f.inst=i.id),
                    (SELECT t FROM live l WHERE l.inst=i.id)
                    FROM installatie i ORDER BY i.laatst DESC""")
            actief = sum(1 for r in rijen if nu - (r[2] or 0) < 2 * 86400)
            versies = {}
            for r in rijen:
                if r[3] and nu - (r[2] or 0) < 7 * 86400:
                    versies[r[3]] = versies.get(r[3], 0) + 1
            delen = {"laadpaal": 0, "batterij": 0, "aircos": 0}
            regels = []
            for (inst, eerst, laatst, versie, gebruik, gt, nfout, sfout, lt) in rijen:
                g = json.loads(gebruik) if gebruik else {}
                o, k = g.get("onderdelen") or {}, g.get("keuzes") or {}
                if o.get("laadpaal"):
                    delen["laadpaal"] += 1
                if o.get("batterij"):
                    delen["batterij"] += 1
                if o.get("aircos"):
                    delen["aircos"] += 1
                tags = []
                if o:
                    tags.append(f"laadpaal {e(o.get('laadpaal_merk') or '')}" if o.get("laadpaal") else "geen laadpaal")
                    if o.get("batterij"):
                        tags.append(f"batterij {e(o.get('omvormer_merk') or '')}")
                    if o.get("huawei_rechtstreeks"):
                        tags.append("Huawei Modbus" + (" + doorgeefluik" if o.get("huawei_doorgeefluik") else ""))
                    for n in ("wagens", "aircos", "verbruikers", "meetpunten"):
                        if o.get(n):
                            tags.append(f"{int(o[n])} {n}")
                    if k.get("tabs_verborgen"):
                        tags.append("verbergt: " + e(", ".join(map(str, k["tabs_verborgen"]))))
                    if k.get("testmodus"):
                        tags.append("testmodus")
                    if k.get("beheer_actief") is False:
                        tags.append("beheer uit")
                live = (f'<a href="/live/{inst}/">👀 meekijken</a> <span class=groen>({wanneer(lt)})</span>'
                        if lt and nu - lt < LIVE_VERS_S else (f"<span>laatst {wanneer(lt)}</span>" if lt else ""))
                fout = f'<a href="/fouten?id={inst}" class=rood>{nfout} soorten · {sfout}×</a>' if nfout else ""
                regels.append(f"<tr><td><code>{inst}</code></td><td>{e(versie) or '–'}</td><td>{wanneer(laatst)}</td>"
                              f"<td>{''.join(f'<span class=tag>{t}</span>' for t in tags) or '<i>geen gebruiksgegevens</i>'}"
                              f"<br><small>{e(k.get('lp_modus') or '')} {('· doel ' + str(int(k['doel_w'])) + ' W') if isinstance(k.get('doel_w'), (int, float)) else ''}</small></td>"
                              f"<td>{fout}</td><td>{live}</td></tr>")
            kaartjes = (f"<div class=k><div>Installaties<b>{len(rijen)}</b></div><div>Actief (48 u)<b>{actief}</b></div>"
                        f"<div>Met laadpaal<b>{delen['laadpaal']}</b></div><div>Met batterij<b>{delen['batterij']}</b></div>"
                        f"<div>Met airco's<b>{delen['aircos']}</b></div>"
                        f"<div>Versies (7 d)<b style='font-size:14px'>{e(', '.join(f'{v}: {n}' for v, n in sorted(versies.items(), reverse=True)) or '–')}</b></div></div>")
            tabel = ("<table><tr><th>Installatie</th><th>Versie</th><th>Laatst gezien</th><th>Onderdelen</th><th>Fouten</th><th>Live</th></tr>"
                     + "".join(regels) + "</table>") if regels else "<p>Nog geen installaties die iets delen.</p>"
            self.stuur(200, pagina("Installaties", kaartjes + tabel + '<p><a href="/export.json">Export (JSON)</a></p>'))

        def fouten(self, inst):
            if inst and not re.fullmatch(r"[0-9a-f]{16}", inst):
                inst = ""
            rijen = opslag.q("SELECT inst, niveau, tekst, plek, aantal, eerst, laatst, versie FROM fout"
                             + (" WHERE inst=?" if inst else "") + " ORDER BY laatst DESC LIMIT 500", *([inst] if inst else []))
            regels = "".join(
                f"<tr><td><a href='/fouten?id={r[0]}'><code>{r[0]}</code></a></td><td class={'rood' if r[1] in ('ERROR', 'CRITICAL') else ''}>{e(r[1])}</td>"
                f"<td>{e(r[2])}{'<br><code>' + e(r[3]) + '</code>' if r[3] else ''}</td><td>{r[4]}×</td><td>{e(r[7])}</td><td>{wanneer(r[6])}</td></tr>"
                for r in rijen)
            titel = f"Fouten van <code>{e(inst)}</code> · <a href='/fouten'>alle</a>" if inst else "Alle fouten"
            self.stuur(200, pagina("Fouten", f"<h2>{titel}</h2><table><tr><th>Installatie</th><th>Niveau</th><th>Melding</th>"
                                            f"<th>Aantal</th><th>Versie</th><th>Laatst</th></tr>{regels}</table>"))

        def live(self, inst, token, rest):
            if not hmac.compare_digest(token, live_token(inst)):
                return self.stuur(403, "Verlopen – open meekijken opnieuw via het overzicht.", "text/plain; charset=utf-8")
            cors = {"Access-Control-Allow-Origin": "*"}
            if rest == "api/status":
                r = opslag.q("SELECT t, status FROM live WHERE inst=?", inst)
                if not r:
                    return self.json(404, {"fout": "meekijken staat uit"}, cors)
                return self.stuur(200, r[0][1], "application/json", cors)
            if rest.startswith("api/"):
                leeg = [] if rest in ("api/gebeurtenissen", "api/kwartieren", "api/prijzen") else {}
                return self.json(200, leeg, cors)
            if rest in ("", "index.html"):
                try:
                    with open(os.path.join(WEB, "index.html"), encoding="utf-8") as f:
                        pagina_km = f.read()
                except OSError:
                    return self.stuur(500, "index.html van Kwartiermeester niet gevonden (KMC_WEB)", "text/plain")
                balk = (f'<div style="position:sticky;top:0;z-index:99;background:#b3261e;color:#fff;padding:6px 12px;'
                        f'font:600 13px system-ui">👀 Meekijken bij installatie {inst} – alleen bekijken, knoppen doen niets</div>')
                pagina_km = pagina_km.replace("<body>", "<body>" + balk, 1)
                # Afgeschermd (sandbox): de pagina draait zonder toegang tot de cookies of andere installaties.
                return self.stuur(200, pagina_km, extra={
                    "Content-Security-Policy": "sandbox allow-scripts; default-src 'self' 'unsafe-inline' data:; "
                                               "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'"})
            return self.stuur(404, "", "text/plain")

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Content-Length", "0")
            self.end_headers()

    return H


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if len(WACHTWOORD) < 12:
        raise SystemExit("Zet KMC_WACHTWOORD (minstens 12 tekens).")
    os.makedirs(DATA, exist_ok=True)
    opslag = Opslag(os.path.join(DATA, "centrale.db"))
    geheim = geheim_laden()

    def opruim_lus():
        while True:
            try:
                opslag.opruimen()
            except Exception as ex:  # noqa: BLE001
                log.warning("Opruimen: %s", ex)
            time.sleep(3600)
    threading.Thread(target=opruim_lus, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", POORT), maak_handler(opslag, geheim))
    log.info("Kwartiermeester Centrale luistert op poort %d", POORT)
    srv.serve_forever()


if __name__ == "__main__":
    main()
