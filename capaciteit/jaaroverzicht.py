"""Jaaroverzicht voor Kwartiermeester: wat je betaalde, je maandpieken en wat zon, batterij en slim laden opbrachten.

Bronnen, per dag: de eigen metingen (tabel kosten) en het ingelezen Fluvius-bestand met kwartiertotalen. De kWh en de
pieken komen van Fluvius als die er zijn (daarop wordt je factuur berekend). Dagen die Kwartiermeester niet zelf mat,
krijgen een geschatte kost: Fluvius-kwartieren × EPEX-prijs van toen × je contractformule.

Een mixin voor de Regelaar in capaciteit.py, net als analyse.py."""
import html
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta

log = logging.getLogger("capaciteit")

KWARTIER = 900
FLUVIUS_MINIMUM_W = 2500
MAANDEN = ("januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus",
           "september", "oktober", "november", "december")
# Alleen uit eigen metingen: hier heeft Fluvius geen zicht op
EIGEN_VELDEN = ("verbruik_kwh", "zon_kwh", "zon_eigen_kwh", "zon_huis_kwh", "batt_huis_kwh", "batt_ontlaad_kwh", "auto_kwh",
                "auto_zon_kwh", "gas_m3", "gas_eur", "zon_eur", "batt_besparing_eur", "auto_besparing_eur", "besparing_eur")
SOM_VELDEN = ("afname_kwh", "injectie_kwh", "afname_eur", "injectie_eur", "vaste_eur")


def _dag(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def _dag_kwartieren(dag):
    """Aantal kwartieren in een kalenderdag: 96, of 92/100 bij de overgang naar zomer- of wintertijd."""
    d = datetime.strptime(dag, "%Y-%m-%d")
    return round(((d + timedelta(days=1)).timestamp() - d.timestamp()) / KWARTIER)


class JaarMixin:
    def _jaar_init(self):
        self.jaar_prijzen = {}     # "2026" -> {cap_tarief, contracten}: blijft na nieuwjaar staan zoals het was
        self._jaar_cache = {}
        self._jaar_epex = None     # "2026-03" -> {"t": eerste kwartier, "p": [€/kWh of None, …], "op": opgehaald}
        self._jaar_epex_bezig = False
        self._jaar_epex_fout = None
        self._jaar_epex_fout_t = 0.0
        self._jaar_epex_lock = threading.Lock()

    def _jaar_prijzen_bijwerken(self, nu):
        """Bewaart de prijzen van het lopende jaar, zodat nieuwe tarieven in januari het vorige jaar niet veranderen."""
        s = self.settings
        nieuw = {"cap_tarief": s.get("cap_tarief") or 0.0, "contracten": [dict(c) for c in s.get("contracten") or []]}
        jaar = datetime.fromtimestamp(nu).strftime("%Y")
        if self.jaar_prijzen.get(jaar) != nieuw:
            self.jaar_prijzen[jaar] = nieuw

    # ------------------------------------------------------------- prijzen
    def _jaar_tarieven(self, jaar, nu):
        """(capaciteitstarief, contracten) die voor dat jaar gelden."""
        s = self.settings
        bewaard = self.jaar_prijzen.get(str(jaar)) if jaar < datetime.fromtimestamp(nu).year else None
        bewaard = bewaard or {}
        cap = bewaard.get("cap_tarief") or s.get("cap_tarief") or 0.0
        if s.get("netgebied") and hasattr(self, "cap_tarief_voor"):  # officieel tarief van dat jaar
            cap = self.cap_tarief_voor(jaar) or cap
        return (cap,
                bewaard.get("contracten") or s.get("contracten") or [])

    def _jaar_contract(self, contracten, dag):
        """Zelfde keuze als actief_contract, maar uit een gegeven lijst."""
        lopend = [c for c in contracten if (c.get("start") or "0000") <= dag]
        return lopend[-1] if lopend else (contracten[0] if contracten else self.settings)

    @staticmethod
    def _jaar_kwartierprijs(c, epex):
        """(all-in afnameprijs, injectieprijs) in €/kWh met de formule van dit contract."""
        afname = (epex * c["prijs_vermenigvuldiger"] + c["prijs_opslag"]) * (1 + c["prijs_btw"] / 100)
        injectie = epex * c["inj_factor"] - c["inj_kost"] if c.get("inj_actief") else c.get("inj_vast", 0.0)
        return afname, injectie

    def _jaar_epex_pad(self):
        return os.path.join(self._data_map(), "epex_historisch.json")

    def _jaar_epex_laden(self):
        with self._jaar_epex_lock:
            if self._jaar_epex is None:
                try:
                    with open(self._jaar_epex_pad(), encoding="utf-8") as f:
                        self._jaar_epex = json.load(f)
                except (OSError, ValueError):
                    self._jaar_epex = {}
            return dict(self._jaar_epex)

    def _jaar_epex_nodig(self, maanden, nu):
        """Welke maanden nog opgehaald moeten worden. De lopende maand hoogstens één keer per dag opnieuw."""
        hier = self._jaar_epex_laden()
        lopend = datetime.fromtimestamp(nu).strftime("%Y-%m")
        uit = []
        for m in sorted(maanden):
            x = hier.get(m)
            if x is None or (x.get("op", "")[:7] == m and (m != lopend or x["op"] != _dag(nu))):
                uit.append(m)
        return uit

    def _jaar_epex_ophalen(self, maanden):
        """In een eigen thread: oude EPEX-prijzen per maand ophalen en bewaren."""
        try:
            for n, m in enumerate(maanden):
                if n:
                    time.sleep(1)
                van = datetime.strptime(m + "-01", "%Y-%m-%d")
                volgende = (van + timedelta(days=32)).replace(day=1)
                t0, t1 = int(van.timestamp()), int(volgende.timestamp())
                prijzen = self.epex_historisch(t0, min(t1 - 1, time.time()))
                rij = [None if q not in prijzen else round(prijzen[q], 5) for q in range(t0, t1, KWARTIER)]
                with self._jaar_epex_lock:
                    self._jaar_epex[m] = {"t": t0, "p": rij, "op": _dag(time.time())}
                    pad = self._jaar_epex_pad()
                    with open(pad + ".tmp", "w", encoding="utf-8") as f:
                        json.dump(self._jaar_epex, f)
                    os.replace(pad + ".tmp", pad)
            self._jaar_epex_fout = None
        except Exception as e:  # noqa: BLE001
            self._jaar_epex_fout, self._jaar_epex_fout_t = str(e), time.time()
            log.info("Jaaroverzicht: oude prijzen niet opgehaald: %s", e)
        finally:
            self._jaar_cache = {}
            self._jaar_epex_bezig = False

    # ------------------------------------------------------------- gegevens
    def _jaar_fluvius(self, van):
        """Fluvius-kwartieren vanaf een tijdstip: {kwartier: (afname, injectie)} in kWh."""
        try:
            with open(os.path.join(self._data_map(), "fluvius.json"), encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return {}
        injectie = data.get("injectie") or {}
        return {int(q): (v, injectie.get(q, 0.0)) for q, v in (data.get("afname") or {}).items() if int(q) >= van}

    def _jaar_pieken(self, fluvius, van, nu):
        """Per maand het hoogste kwartier, met per kwartier de Fluvius-meting als die er is."""
        bron = {q: (v[0] * 4000, True) for q, v in fluvius.items()}
        for r in self.db.kwartieren(van):
            if r["gem_w"] is not None:
                bron.setdefault(r["ts"], (r["gem_w"], False))
        uit = {}
        for q, (w, is_fluvius) in bron.items():
            x = uit.setdefault(_dag(q)[:7], {"piek_w": -1, "ts": None, "n": 0, "fluvius": 0})
            x["n"] += 1
            x["fluvius"] += is_fluvius
            if w > x["piek_w"]:
                x["piek_w"], x["ts"] = w, q
        for m, x in uit.items():
            begin = datetime.strptime(m + "-01", "%Y-%m-%d")
            eind = min((begin + timedelta(days=32)).replace(day=1).timestamp(), nu)
            x["piek_w"] = round(x["piek_w"])
            x["dekking"] = min(x["n"] / max((eind - begin.timestamp()) / KWARTIER, 1), 1.0)
        return uit

    def _jaar_dag(self, dag, rij, kwartieren, contracten, epex):
        """Eén dag: kWh en kosten. `kwartieren` is de Fluvius-dag (of None als die niet volledig is)."""
        c = self._jaar_contract(contracten, dag)
        vast = (rij or {}).get("vaste_eur") or (c.get("vaste_kost") or 0.0) / 365
        eigen_a, eigen_i = (rij or {}).get("afname_kwh") or 0.0, (rij or {}).get("injectie_kwh") or 0.0
        eigen_eur = (rij or {}).get("afname_eur") or 0.0
        if not kwartieren:
            return {"afname_kwh": eigen_a, "injectie_kwh": eigen_i, "afname_eur": eigen_eur,
                    "injectie_eur": rij.get("injectie_eur") or 0.0, "vaste_eur": vast,
                    "geschat": False, "zonder_prijs": eigen_a > 0.5 and not eigen_eur}
        a, i = sum(v[0] for _, v in kwartieren), sum(v[1] for _, v in kwartieren)
        uit = {"afname_kwh": a, "injectie_kwh": i, "afname_eur": 0.0, "injectie_eur": 0.0, "vaste_eur": vast,
               "geschat": False, "zonder_prijs": False}
        # Kwartiermeester mat (bijna) hetzelfde: dan is zijn kost, aan de prijs van elk moment, de juiste
        if eigen_eur and abs(eigen_a - a) <= max(0.2 * a, 0.5) and abs(eigen_i - i) <= max(0.2 * i, 0.5):
            uit["afname_eur"] = eigen_eur * (a / eigen_a if eigen_a > 0.5 else 1.0)
            uit["injectie_eur"] = (rij.get("injectie_eur") or 0.0) * (i / eigen_i if eigen_i > 0.5 else 1.0)
            return uit
        maand = epex.get(dag[:7]) or {"t": 0, "p": []}
        geprijsd = 0
        for q, (ka, ki) in kwartieren:
            n = (q - maand["t"]) // KWARTIER
            e = maand["p"][n] if 0 <= n < len(maand["p"]) else None
            if e is None:
                continue
            geprijsd += 1
            pa, pi = self._jaar_kwartierprijs(c, e)
            uit["afname_eur"] += ka * pa
            uit["injectie_eur"] += ki * pi
        uit["geschat"] = geprijsd >= 0.95 * len(kwartieren)
        uit["zonder_prijs"] = not uit["geschat"]
        if uit["zonder_prijs"]:
            uit["afname_eur"] = uit["injectie_eur"] = 0.0
        return uit

    # ------------------------------------------------------------- overzicht
    def jaaroverzicht(self, jaar=None):
        nu = time.time()
        d = datetime.fromtimestamp(nu)
        if self.kosten is not None:
            with self.lock:
                self._kosten_bewaren()
        try:
            stempel = os.path.getmtime(os.path.join(self._data_map(), "fluvius.json"))
        except OSError:
            stempel = 0
        s = self.settings
        sleutel = (jaar, stempel, d.date(), s.get("netgebied"), s.get("cap_tarief"), json.dumps(s.get("contracten") or [], sort_keys=True))
        c = self._jaar_cache.get(jaar)
        if c and c[0] == sleutel and nu - c[1] < 300 and not c[2].get("prijzen_bezig"):
            return c[2]
        uit = self._jaaroverzicht(jaar, nu)
        self._jaar_cache[jaar] = (sleutel, nu, uit)
        return uit

    def _jaaroverzicht(self, jaar, nu):
        d = datetime.fromtimestamp(nu)
        alle_rijen = {r["dag"]: r for r in self.db.kosten_dagen("2000-01-01")}
        fl_alles = self._jaar_fluvius(0)
        jaren = sorted({int(x[:4]) for x in alle_rijen}
                       | ({datetime.fromtimestamp(q).year for q in (min(fl_alles), max(fl_alles))} if fl_alles else set())
                       | ({d.year}))
        jaren = list(range(jaren[0], jaren[-1] + 1))
        if jaar not in jaren:
            # In januari wil je het voorbije jaar zien
            jaar = d.year - 1 if d.month == 1 and d.year - 1 in jaren else d.year
        van = datetime(jaar - 1, 1, 1).timestamp()
        tot = datetime(jaar + 1, 1, 1).timestamp()
        fluvius = {q: v for q, v in fl_alles.items() if van <= q < tot}
        del fl_alles
        fl_dagen = {}
        for q in sorted(fluvius):
            fl_dagen.setdefault(_dag(q), []).append((q, fluvius[q]))
        fl_dagen = {x: l for x, l in fl_dagen.items() if len(l) >= 0.95 * _dag_kwartieren(x)}
        cap_tarief, contracten = self._jaar_tarieven(jaar, nu)

        # Dagen met alleen Fluvius: daarvoor zijn de oude EPEX-prijzen nodig
        kaal = {x[:7] for x in fl_dagen if x[:4] == str(jaar) and not (alle_rijen.get(x) or {}).get("afname_eur")}
        kaal |= {x[:7] for x, l in fl_dagen.items() if x[:4] == str(jaar) and x in alle_rijen
                 and abs((alle_rijen[x].get("afname_kwh") or 0.0) - sum(v[0] for _, v in l)) > 0.5}
        nodig = self._jaar_epex_nodig(kaal, nu)
        if nodig and not self._jaar_epex_bezig and nu - self._jaar_epex_fout_t > 900:
            self._jaar_epex_bezig = True
            threading.Thread(target=self._jaar_epex_ophalen, args=(nodig,), daemon=True).start()
        bezig = bool(nodig) and self._jaar_epex_bezig  # vóór het inlezen: is het ophalen intussen klaar, dan vraagt de pagina het opnieuw
        epex = self._jaar_epex_laden()

        pieken = self._jaar_pieken(fluvius, van, nu)
        pieken = {m: x for m, x in pieken.items() if m <= f"{jaar}-12"}
        laatste_dag = min(datetime(jaar, 12, 31), d.replace(hour=0, minute=0, second=0, microsecond=0))
        maanden = []
        dag_kwh = {}
        eigen_rijen = []
        for nr in range(1, 13):
            begin = datetime(jaar, nr, 1)
            if begin > laatste_dag:
                break
            m = begin.strftime("%Y-%m")
            rij = {"maand": m, "verwacht": 0, "dagen": 0, "geschat": 0, "zonder_prijs": 0, **dict.fromkeys(SOM_VELDEN, 0.0)}
            eigen = []
            x = begin
            while x.month == nr and x <= laatste_dag:
                dag = x.strftime("%Y-%m-%d")
                x += timedelta(days=1)
                rij["verwacht"] += 1
                meting = alle_rijen.get(dag)
                if meting:
                    eigen.append(meting)
                if not meting and dag not in fl_dagen:
                    continue
                r = self._jaar_dag(dag, meting, fl_dagen.get(dag), contracten, epex)
                rij["dagen"] += 1
                rij["geschat"] += r["geschat"]
                rij["zonder_prijs"] += r["zonder_prijs"]
                for k in SOM_VELDEN:
                    rij[k] += r[k]
                dag_kwh[dag[5:]] = r["afname_kwh"]
            eigen_rijen += eigen
            som = self._optellen(eigen)
            rij.update({k: som.get(k, 0.0) for k in EIGEN_VELDEN})
            rij["eigen_dagen"] = len(eigen)
            p = pieken.get(m)
            rij["piek_w"], rij["piek_ts"] = (p["piek_w"], p["ts"]) if p else (None, None)
            rij["piek_dekking"] = round(p["dekking"], 3) if p else 0.0
            rij["piek_fluvius"] = bool(p and p["fluvius"] >= 0.5 * p["n"])
            grens = f"{jaar - 1}-{nr + 1:02d}" if nr < 12 else f"{jaar}-01"
            twaalf = [max(y["piek_w"], FLUVIUS_MINIMUM_W) for k, y in pieken.items() if grens <= k <= m]
            rij["cap_eur"] = sum(twaalf) / len(twaalf) / 1000 * cap_tarief / 12 if p and cap_tarief else None
            rij["energie_eur"] = rij["afname_eur"] - rij["injectie_eur"] + rij["vaste_eur"]
            rij["totaal_eur"] = rij["energie_eur"] + (rij["cap_eur"] or 0.0)
            maanden.append(rij)

        tot_rij = {k: sum(m[k] or 0 for m in maanden) for k in SOM_VELDEN + (
            "verwacht", "dagen", "geschat", "zonder_prijs", "eigen_dagen", "energie_eur", "cap_eur", "totaal_eur")}
        som = self._optellen(eigen_rijen)
        tot_rij.update({k: som.get(k, 0.0) for k in EIGEN_VELDEN})
        met_piek = [m for m in maanden if m["piek_w"] is not None]
        hoogste = max(met_piek, key=lambda m: m["piek_w"], default=None)
        vol = [m for m in maanden if m["dagen"] == m["verwacht"] and m["verwacht"] >= 28 and not m["zonder_prijs"]]
        opbrengst = [r["dag"] for r in eigen_rijen if any((r.get(k) or 0.0) > 0 for k in ("zon_eur", "batt_huis_eur", "auto_ref_eur"))]
        rond = lambda r: {k: round(v, 3) if isinstance(v, float) else v for k, v in r.items()}  # noqa: E731
        return {
            "jaar": jaar, "jaren": jaren[::-1], "lopend": jaar == d.year, "tot": laatste_dag.strftime("%Y-%m-%d"),
            "maanden": [rond(m) for m in maanden], "totaal": rond(tot_rij),
            "cap_tarief": cap_tarief, "doel_w": self.settings.get("doel_w"),
            "gem_piek_w": round(sum(max(m["piek_w"], FLUVIUS_MINIMUM_W) for m in met_piek) / len(met_piek)) if met_piek else None,
            "hoogste": {"piek_w": hoogste["piek_w"], "ts": hoogste["piek_ts"]} if hoogste else None,
            "duurste": max(vol, key=lambda m: m["totaal_eur"])["maand"] if len(vol) > 1 else None,
            "goedkoopste": min(vol, key=lambda m: m["totaal_eur"])["maand"] if len(vol) > 1 else None,
            "opbrengst_sinds": min(opbrengst) if opbrengst else None,
            "fluvius_tot": max((x for x in fl_dagen if x[:4] == str(jaar)), default=None),
            "vorig": self._jaar_vorig(jaar, alle_rijen, fl_dagen, dag_kwh, pieken, met_piek),
            "prijzen_bezig": bezig, "prijzen_fout": self._jaar_epex_fout if nodig else None,
        }

    @staticmethod
    def _jaar_vorig(jaar, alle_rijen, fl_dagen, dag_kwh, pieken, met_piek):
        """Vergelijking met het jaar ervoor, alleen over dezelfde dagen en dezelfde maanden."""
        nu_kwh = toen_kwh = 0.0
        dagen = 0
        for md, kwh in dag_kwh.items():
            dag = f"{jaar - 1}-{md}"
            if dag in fl_dagen:
                toen = sum(v[0] for _, v in fl_dagen[dag])
            elif dag in alle_rijen:
                toen = alle_rijen[dag].get("afname_kwh") or 0.0
            else:
                continue
            nu_kwh, toen_kwh, dagen = nu_kwh + kwh, toen_kwh + toen, dagen + 1
        paren = []
        for m in met_piek:
            p = pieken.get(f"{jaar - 1}-{m['maand'][5:]}")
            if p and p["dekking"] >= 0.9 and m["piek_dekking"] >= 0.9:
                paren.append((max(m["piek_w"], FLUVIUS_MINIMUM_W), max(p["piek_w"], FLUVIUS_MINIMUM_W)))
        if dagen < 28:
            return None
        return {"jaar": jaar - 1, "dagen": dagen, "afname_nu_kwh": round(nu_kwh), "afname_toen_kwh": round(toen_kwh),
                "piek_maanden": len(paren),
                "piek_nu_w": round(sum(a for a, _ in paren) / len(paren)) if paren else None,
                "piek_toen_w": round(sum(b for _, b in paren) / len(paren)) if paren else None}

    # ------------------------------------------------------------- afdrukbaar rapport
    def jaarrapport_html(self, jaar=None):
        o = self.jaaroverzicht(jaar)
        t, j = o["totaal"], o["jaar"]
        e = lambda x: html.escape(str(x))  # noqa: E731

        def g(v, n=0):
            if v is None:
                return "–"
            return f"{v:,.{n}f}".replace(",", " ").replace(".", ",").replace("-", "−")

        def eur(v, n=0):
            return "–" if v is None else f"€ {g(v, n)}"
        datum = lambda x: datetime.strptime(x, "%Y-%m-%d").strftime("%d/%m/%Y")  # noqa: E731
        tegel = lambda kop, v, sub: f"<div><small>{kop}</small><b>{v}</b><span>{sub}</span></div>"  # noqa: E731
        hoog = o["hoogste"]
        tegels = (
            tegel("Stroom samen", ("minstens " if t["zonder_prijs"] or t["dagen"] < t["verwacht"] else "") + eur(t["totaal_eur"]), f"{eur(t['energie_eur'])} energie + {eur(t['cap_eur']) if o['cap_tarief'] else '–'} capaciteitstarief")
            + tegel("Van het net", f"{g(t['afname_kwh'])} kWh", f"{g(t['injectie_kwh'])} kWh teruggeleverd")
            + tegel("Gemiddelde maandpiek", f"{g((o['gem_piek_w'] or 0) / 1000, 2)} kW" if o["gem_piek_w"] else "–",
                    f"hoogste {g(hoog['piek_w'] / 1000, 2)} kW op {datetime.fromtimestamp(hoog['ts']):%d/%m om %H:%M}" if hoog else "")
            + tegel("Opgeleverd", eur(t["besparing_eur"]) if o["opbrengst_sinds"] else "–",
                    f"gemeten sinds {datum(o['opbrengst_sinds'])}" if o["opbrengst_sinds"] else "nog niet gemeten"))
        rijen = ""
        for m in o["maanden"]:
            ster = "*" if m["geschat"] else ""
            leeg = not m["dagen"]
            deel = "" if m["dagen"] == m["verwacht"] else f" ({m['dagen']}/{m['verwacht']} dagen)"
            duur = m["dagen"] and m["zonder_prijs"] == m["dagen"]
            rijen += (f"<tr><td>{MAANDEN[int(m['maand'][5:]) - 1]}{deel}</td>"
                      f"<td>{'–' if leeg else g(m['afname_kwh'])}</td><td>{'–' if leeg else g(m['injectie_kwh'])}</td>"
                      f"<td>{'–' if leeg or duur else eur(m['energie_eur'], 2) + ster}</td>"
                      f"<td>{g(m['piek_w'] / 1000, 2) if m['piek_w'] is not None else '–'}</td><td>{eur(m['cap_eur'], 2)}</td>"
                      f"<td>{'–' if leeg or duur else eur(m['totaal_eur'], 2) + ster}</td>"
                      f"<td>{eur(m['besparing_eur'], 2) if m['eigen_dagen'] else '–'}</td></tr>")
        noten = self._jaar_noten(o)
        return f"""<!doctype html><html lang=nl><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>Jaaroverzicht {j} – Kwartiermeester</title>
<style>body{{font:14px system-ui,sans-serif;color:#111;background:#fff;max-width:900px;margin:24px auto;padding:0 16px}}
h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:16px;margin:22px 0 6px}} .t{{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px;margin:16px 0}}
.t div{{border:1px solid #ddd;border-radius:8px;padding:10px 12px}} .t small,.t span{{display:block;color:#555;font-size:12.5px}} .t b{{font-size:22px}}
.w{{overflow-x:auto}} table{{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}} th,td{{padding:6px 8px;border-bottom:1px solid #ddd;text-align:right;white-space:nowrap}}
th:first-child,td:first-child{{text-align:left}} th{{background:#f1f4f3}} tfoot td{{font-weight:700;border-top:2px solid #333}} li{{color:#555;font-size:12.5px;margin:3px 0}}
.knop{{padding:8px 14px;font:inherit;margin:10px 0}} @media print{{.knop{{display:none}} body{{margin:0}}}}</style></head><body>
<button class=knop onclick="window.print()">🖨️ Afdrukken of bewaren als PDF</button>
<h1>Jaaroverzicht {j}</h1><div>{f"Tot en met {datum(o['tot'])} · " if o['lopend'] else ""}{t['dagen']} van {t['verwacht']} dagen met gegevens · opgemaakt {datetime.now():%d/%m/%Y}</div>
<div class=t>{tegels}</div>
<div class=w><table><thead><tr><th>Maand</th><th>Van net (kWh)</th><th>Terug (kWh)</th><th>Energie</th><th>Piek (kW)</th><th>Capaciteit</th><th>Samen</th><th>Opgeleverd</th></tr></thead>
<tbody>{rijen}</tbody><tfoot><tr><td>Totaal</td><td>{g(t['afname_kwh'])}</td><td>{g(t['injectie_kwh'])}</td><td>{eur(t['energie_eur'], 2)}</td><td></td>
<td>{eur(t['cap_eur'], 2) if o['cap_tarief'] else '–'}</td><td>{eur(t['totaal_eur'], 2)}</td><td>{eur(t['besparing_eur'], 2)}</td></tr></tfoot></table></div>
<h2>Wat zon, batterij en slim laden opbrachten</h2>
<div class=t>{tegel("Eigen zonnestroom", eur(t['zon_eur'], 2), f"{g(t['zon_huis_kwh'])} kWh rechtstreeks in huis")}{tegel("Batterij", eur(t['batt_besparing_eur'], 2), f"{g(t['batt_ontlaad_kwh'])} kWh geleverd, netladen afgetrokken")}{tegel("Slim laden", eur(max(t['auto_besparing_eur'], 0), 2), f"{g(t['auto_kwh'])} kWh geladen, {g(t['auto_zon_kwh'])} kWh met zon")}</div>
<h2>Hoe dit berekend is</h2><ul>{"".join(f"<li>{e(n)}</li>" for n in noten)}</ul></body></html>"""

    @staticmethod
    def _jaar_noten(o):
        t = o["totaal"]
        datum = lambda x: datetime.strptime(x, "%Y-%m-%d").strftime("%d/%m/%Y")  # noqa: E731
        uit = ["Energie is afname min teruglevering plus de vaste vergoeding van je contract. Dit is een berekening, geen factuur."]
        if t["geschat"]:
            uit.append(f"* {t['geschat']} dagen heeft Kwartiermeester niet zelf gemeten. Die kost is geschat: je Fluvius-kwartieren × de "
                       "EPEX-prijs van toen × je contractformule. Had je toen een vast of ander contract, dan betaalde je iets anders.")
        if t["zonder_prijs"]:
            uit.append(f"Voor {t['zonder_prijs']} dagen is er nog geen prijs. Die kWh tellen mee, de kost niet: het totaal in euro ligt dus hoger.")
        if t["verwacht"] - t["dagen"]:
            uit.append(f"Voor {t['verwacht'] - t['dagen']} dagen zijn er geen gegevens: het echte totaal ligt dus hoger. Lees je Fluvius-kwartiertotalen in (Analyse → Controle met Fluvius) om ze aan te vullen.")
        gaten = [MAANDEN[int(m["maand"][5:]) - 1] for m in o["maanden"] if m["piek_dekking"] < 0.9]
        if gaten:
            uit.append("De maandpiek is onvolledig gemeten in " + ", ".join(gaten) + ". De echte piek kan hoger liggen.")
        if o["cap_tarief"]:
            uit.append(f"Capaciteitstarief: elke maand het gemiddelde van je laatste 12 maandpieken (minstens 2,5 kW) × € {o['cap_tarief']:.2f} per kW per jaar.".replace(f"{o['cap_tarief']:.2f}", f"{o['cap_tarief']:.2f}".replace(".", ",")))
        else:
            uit.append("Het capaciteitstarief is niet ingevuld (Instellingen → Prijzen) en zit dus niet in het totaal.")
        if o["opbrengst_sinds"]:
            uit.append(f"De opbrengst is alleen gemeten door Kwartiermeester zelf, sinds {datum(o['opbrengst_sinds'])}. De maanden ervoor staan er niet in.")
        return uit
