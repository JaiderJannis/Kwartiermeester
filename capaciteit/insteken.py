"""
Insteekherinnering: 's avonds een melding als een wagen die binnenkort vertrekt niet aan de laadpaal hangt.

Zonder kabel maakt Kwartiermeester geen laadplan, en vroeger zei hij daar niets over. Nu kijkt hij één keer per avond
op een vast uur. Is er morgen veel zon over, dan geeft hij ook een tip om een wagen aan te hangen die niet weg moet.

Bij twijfel (sensor onleesbaar, of niet duidelijk wélke wagen er hangt) zwijgt hij: een valse herinnering is erger.
"""
import logging
import time
from datetime import datetime, timedelta

from nacht import ONLEESBAAR, laatste_moment, opsomming, uur_geldig

log = logging.getLogger("capaciteit")

VENSTER_S = 3600          # zo lang na het ingestelde uur nog proberen (herstart, sensor even weg)
SOC_WACHT_S = 600         # zo lang wachten op een onleesbaar batterij-%; daarna herinneren zonder %
VERTREK_BINNEN_S = 30 * 3600
TE_KORT_S = 2 * 3600      # vertrekt hij zo snel al, dan telt het vertrek daarna
SOC_SPELING = 2           # zoveel % onder het doel is goed genoeg
ZON_MIN_KWH = 8           # vanaf zoveel bruikbare zon over geven we de tip
ZON_PLAATS_KWH = 5        # en zoveel moet er minstens nog in de wagen kunnen
ZONDER_ANTWOORD = ONLEESBAAR + ("booting",)
DAGEN = ("maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag", "zondag")


def zon_over(uren, bat_kwh, bat_max_kw, min_kw, max_kw):
    """Hoeveel kWh zon kan de auto krijgen? uren = [(zon kWh, huis kWh)] per uur. De batterij gaat eerst; wat overblijft
    telt alleen als het genoeg is om de laadpaal te laten starten."""
    totaal = 0.0
    for zon, huis in uren:
        rest = max(zon - huis, 0.0)
        bat = min(rest, bat_kwh, bat_max_kw)
        bat_kwh -= bat
        rest -= bat
        if rest >= min_kw:
            totaal += min(rest, max_kw)
    return totaal


class InstekenMixin:
    def _insteken_init(self):
        # moment = ts van de controle; gezien = eerste poging; klaar = afgerond; tekst = wat we meldden ("" = niets nodig)
        self.insteken = {}
        self._kabel_cache = None

    def _insteken_herstel(self, st):
        self.insteken = st if isinstance(st, dict) else {}

    def _insteken_overslaan(self, nu):
        """Na het aanzetten of verschuiven van het uur: een uur dat net voorbij is telt pas vanaf morgen."""
        uur = self.settings.get("insteken_uur")
        if uur_geldig(uur):
            self.insteken = {"moment": laatste_moment(nu, uur), "klaar": True}

    # ---------------------------------------------------------------- wie hangt er aan de kabel?
    def _kabel_standen(self, nu):
        """id → True (hangt eraan), False (hangt er niet aan) of None (niet te zeggen). Hoogstens 1× per 30 s gelezen."""
        if self._kabel_cache and 0 <= nu - self._kabel_cache[0] < 30:
            return self._kabel_cache[1]
        wagens = self.settings.get("voertuigen") or []
        eigen = {}
        for w in wagens:
            eigen[w["id"]] = None
            if w.get("verbonden_entiteit"):
                try:
                    st = str(self.ha.toestand(w["verbonden_entiteit"]).get("state") or "").strip().lower()
                    eigen[w["id"]] = None if st in ONLEESBAAR else st in self.VERBONDEN_JA
                except Exception as e:  # noqa: BLE001
                    log.info("Insteekherinnering: kabel van %s lezen: %s", w["naam"], e)
        # Een onbereikbare laadpaal telt elders als 'niet verbonden'; hier weten we het dan gewoon niet.
        paal = self.lp_verbonden
        if str(getattr(self, "lp_status_tekst", None) or "").strip().lower() in ZONDER_ANTWOORD:
            paal = None
        if paal is False:      # niets aan de laadpaal: dat klopt ook als de wagen zelf nog een oude stand meldt
            uit = {i: False for i in eigen}
        elif paal is None:
            uit = eigen
        elif len(wagens) == 1:
            uit = {i: True for i in eigen}
        else:                  # er hangt er één: alleen zeker als precies één wagen dat zelf ook zegt
            ja = [i for i, k in eigen.items() if k]
            uit = {i: (i == ja[0]) if len(ja) == 1 else None for i in eigen}
        self._kabel_cache = (nu, uit)
        return uit

    # ---------------------------------------------------------------- wat is er nodig?
    def _insteken_vertrek(self, w, nu):
        """(tijdstip, doel %) van het vertrek waarvoor deze wagen vanavond aan de kabel moet, of None."""
        s = self.settings
        gekozen = self.voertuig()
        if s["lp_plan_actief"] and gekozen and gekozen["id"] == w["id"]:  # een laadplan gaat voor op het weekschema
            volgende = lambda t: (self.vertrek_om(t, s["lp_plan_vertrek"]), s["lp_plan_soc"])
        else:
            volgende = lambda t: self.vertrek_van(t, w)
        v = volgende(nu)
        if v and v[0] - nu < TE_KORT_S:
            v = volgende(v[0])
        return (v[0], min(v[1], w["max_soc"])) if v and v[0] - nu <= VERTREK_BINNEN_S else None

    def _insteken_zon(self, nu, tot=None):
        """Zon (kWh) die morgen voor de auto overblijft, tot het vertrek van de wagen."""
        s = self.settings
        dag = datetime.fromtimestamp(nu).replace(minute=0, second=0, microsecond=0)
        if dag.hour >= 12:
            dag = dag.replace(hour=0) + timedelta(days=1)
        uren = []
        for i in range(24):
            van = dag.timestamp() + i * 3600
            if datetime.fromtimestamp(van).date() != dag.date() or (tot and van + 3600 > tot):
                break
            uren.append((max(self.zon_kwh_tussen(van, van + 3600) or 0.0, 0.0), self.huis_kwh_op(van, nu) * 4))
        bat = 0.0
        if self.soc is not None:  # 's morgens is de thuisbatterij wellicht leeg: voorzichtig rekenen
            bat = max(s["lp_zon_batterij_soc"] - s["bat_min_soc"], 0) / 100 * s["batterij_capaciteit_kwh"]
        return zon_over(uren, bat, s["batterij_max_w"] / 1000, self.lp_min_w() / 1000, self.lp_max_w() / 1000)

    def _insteken_zontip(self, nu, los, info):
        """(wagen, kWh) voor de wagen die morgen het meeste zon kan gebruiken, of None."""
        s = self.settings
        if not s.get("insteken_zon") or s["lp_modus"] not in ("zon", "slim"):
            return None
        beste = None
        for w in los:
            soc = info[w["id"]]["soc"]
            if soc is None:
                continue
            plaats = (w["max_soc"] - soc) / 100 * w["capaciteit_kwh"]
            if plaats < ZON_PLAATS_KWH:
                continue
            v = self.vertrek_van(nu, w)
            kwh = self._insteken_zon(nu, v[0] if v else None)
            if kwh >= ZON_MIN_KWH and (not beste or min(kwh, plaats) > beste[2]):
                beste = (w, kwh, min(kwh, plaats))
        return beste and beste[:2]

    # ---------------------------------------------------------------- controle
    def _insteken_controle(self, nu):
        s, n = self.settings, self.insteken
        wagens = s.get("voertuigen") or []
        if not s.get("m_insteken") or not uur_geldig(s.get("insteken_uur")):
            return
        moment = laatste_moment(nu, s["insteken_uur"])
        if nu - moment >= VENSTER_S or (n.get("moment") == moment and n.get("klaar")):
            return
        if n.get("moment") != moment:
            n = self.insteken = {"moment": moment, "gezien": nu, "klaar": False}
        if not wagens or s["lp_modus"] == "uit" or self.vakantie_aan():
            n["klaar"] = True
            return
        kabel, info = self._kabel_standen(nu), self.wagens_info(nu)
        nodig, los, wacht = [], [], False
        for w in wagens:
            hangt, soc = kabel.get(w["id"]), info[w["id"]]["soc"]
            v = self._insteken_vertrek(w, nu)
            if hangt:
                continue
            if v and soc is not None and soc >= v[1] - SOC_SPELING:
                v = None  # genoeg geladen voor dit vertrek
            if hangt is None:
                wacht = wacht or bool(v)
                continue
            if v and soc is None and w.get("soc_entiteit") and nu - n["gezien"] < SOC_WACHT_S:
                wacht = True
            if v:
                nodig.append((v[0], w, v[1], soc))
            else:
                los.append(w)
        if wacht and nu + 60 < moment + VENSTER_S:
            return  # straks opnieuw: één melding met alles erin
        n["klaar"] = True
        nodig.sort(key=lambda x: x[0])
        aan = next((w for w in wagens if kabel.get(w["id"])), None)
        tip = None
        if not aan and los:
            try:
                tip = self._insteken_zontip(nu, los, info)
            except Exception as e:  # noqa: BLE001
                log.info("Insteekherinnering, zon van morgen: %s", e)
        self._insteken_melden(nu, nodig, aan, tip)

    def _insteken_melden(self, nu, nodig, aan, tip):
        zinnen, namen = [], [w["naam"] for _, w, _, _ in nodig]
        vandaag = datetime.fromtimestamp(nu).date()
        for t, w, doel, soc in nodig:
            d = datetime.fromtimestamp(t)
            dag = {0: "vandaag", 1: "morgen"}.get((d.date() - vandaag).days, DAGEN[d.weekday()])
            zinnen.append(f"{w['naam']} vertrekt {dag} om {d:%H:%M}"
                          + (f" en staat op {soc:.0f} % (doel {doel:.0f} %)." if soc is not None else "."))
        if nodig and aan:
            zinnen.append(f"{aan['naam']} hangt nu aan de laadpaal: wissel zodra die klaar is.")
        elif len(nodig) > 1:
            zinnen.append(f"Begin met {namen[0]} en wissel zodra die klaar is.")
        if tip:
            wagen, kwh = tip
            dag = "morgen" if datetime.fromtimestamp(nu).hour >= 12 else "vandaag"
            zinnen.append(f"Er is {dag} ± {kwh:.0f} kWh zon over. "
                          + (f"Hang {wagen['naam']} eraan zodra {namen[-1]} vertrekt." if nodig else
                             f"Hang {wagen['naam']} aan de laadpaal, dan laadt hij met je eigen zon."))
        tekst = self.insteken["tekst"] = " ".join(zinnen)
        if not tekst:
            return
        self.gebeurtenis("Insteekherinnering laadpaal: " + tekst)
        ids = [w["id"] for _, w, _, _ in nodig] + ([tip[0]["id"]] if tip else [])
        # Een herinnering op een uur dat je zelf koos mag niet stil aankomen; een zontip wel.
        self.melding("insteken", f"🔌 Steek {opsomming(namen)} in" if nodig else "☀️ Morgen veel zon over"
                     if datetime.fromtimestamp(nu).hour >= 12 else "☀️ Vandaag veel zon over",
                     tekst, wacht_s=0, dringend=bool(nodig), wagens=ids)

    def insteken_status(self, nu=None):
        s, n, nu = self.settings, self.insteken, nu or time.time()
        kabel = self._kabel_standen(nu)
        wagens = s.get("voertuigen") or []
        return {"aan": bool(s.get("m_insteken")), "uur": s.get("insteken_uur"), "modus_uit": s["lp_modus"] == "uit",
                "wagens": [{"naam": w["naam"], "kabel": kabel.get(w["id"]),
                            "vertrek": (self._insteken_vertrek(w, nu) or (None,))[0]} for w in wagens],
                "laatst": {"ts": n["moment"], "tekst": n["tekst"]} if n.get("klaar") and "tekst" in n else None}
