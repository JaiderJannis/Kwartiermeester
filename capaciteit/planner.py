"""
Samen plannen: één planning voor de batterij (netladen), de auto en de airco's.

Zonder samen plannen kiest elk toestel apart de goedkoopste kwartieren, met een vast geschat vermogen. Vallen die
samen, dan moet er in het kwartier zelf iets wijken om onder het piekdoel te blijven, en is het goedkope moment
voor dat toestel voorbij. Hier krijgt elk komend kwartier een 'kamer': het vermogen dat onder het piekdoel nog vrij
is naast het verwachte huisverbruik. Auto, batterij en airco's verdelen die kamer:
  1. de auto (die heeft een vertrekuur), in de goedkoopste kwartieren waar hij past;
  2. de batterij, in wat er dan nog vrij is – of eerst, als dat samen goedkoper is en de auto toch op tijd klaar is;
  3. de airco's: kort voorverwarmen (of voorkoelen) vlak voor de prijs stijgt, als er nog plaats is.
De piekbewaking in het kwartier zelf blijft altijd het laatste woord hebben.
"""
import logging
import math
from datetime import datetime

log = logging.getLogger("capaciteit")

KWARTIER = 900
KAMER_UREN = 38            # verder vooruit zijn er nooit prijzen
HUIS_SPELING = 1.25        # het profiel is een mediaan: wat extra ruimte voor gewone schommelingen
BAT_MIN_W = 300            # onder dit vermogen start het netladen niet (zie _batterij_sturen)
BAT_DEEL_W = 1000          # zoveel moet er minstens over zijn om een kwartier met de auto te delen
AIRCO_KWARTIEREN = 3       # zo lang (max.) voorverwarmen
AIRCO_VENSTER = 8          # binnen zoveel kwartieren voor de prijsstijging
AIRCO_VERSCHIL = 0.20      # minstens zoveel goedkoper dan de uren erna
AIRCO_MIN_EUR = 0.03


def _q(ts):
    return int(ts) // KWARTIER * KWARTIER


def _uren(q, nu):
    """Hoeveel uur van dit kwartier er nog komt."""
    return min(max(q + KWARTIER - nu, 0), KWARTIER) / 3600


def auto_verdelen(kandidaten, nodig_wh, kamer, min_w, max_w, nu, extra_w=0.0):
    """Goedkoopste kwartieren waar de auto past. kandidaten = [(prijs, q)]; extra_w = wat de auto op minimumstroom
    boven de kamer mag gaan (de marge onder het echte doel). Geeft ({q: W}, geplande Wh, past alles?)."""
    uit, rest, krap = {}, nodig_wh, []
    for p, q in sorted(kandidaten):
        if rest <= 1:
            break
        uren = _uren(q, nu)
        if uren <= 0:
            continue
        vrij = kamer.get(q, 0.0)
        w = min(vrij, max_w)
        if w < min_w:
            if vrij + extra_w < min_w:
                krap.append(q)
                continue
            w = min_w
        w = max(min(w, rest / uren), min_w)
        uit[q] = w
        rest -= w * uren
    past = rest <= 1
    for q in krap:  # past niet onder het doel: toch proberen op minimumstroom, de piekbewaking beslist
        if rest <= 1:
            break
        uit[q] = min_w
        rest -= min_w * _uren(q, nu)
    return uit, nodig_wh - max(rest, 0), past


def prijsstijgingen(reeks):
    """Momenten waarop de prijs duidelijk stijgt: [(q, gemiddelde prijs van de 2 uur erna)], per 4 uur hoogstens één."""
    gevonden = []
    for i in range(4, len(reeks) - 3):
        voor, na = reeks[i - 4:i], reeks[i:i + 8]
        if na[-1][0] - voor[0][0] != (len(voor) + len(na) - 1) * KWARTIER:
            continue  # gat in de prijzen
        pv, pn = sum(p for _, p in voor) / len(voor), sum(p for _, p in na) / len(na)
        if pn - pv >= AIRCO_MIN_EUR and pv <= pn * (1 - AIRCO_VERSCHIL):
            gevonden.append((pn - pv, reeks[i][0], pn))
    uit = []
    for _, q, pn in sorted(gevonden, key=lambda x: (-x[0], x[1])):
        if all(abs(q - a) >= 4 * 3600 for a, _ in uit):
            uit.append((q, pn))
    return sorted(uit)


def aircos_verdelen(aircos, reeks, kamer, nu):
    """aircos = [(id, extra W)]. Geeft {id: {q: W}}: de kwartieren vlak voor een prijsstijging, waar er nog plaats is.
    reeks mag ook de voorbije uren bevatten, zodat een lopende voorverwarming gelijk blijft."""
    prijs, kamer, uit = dict(reeks), dict(kamer), {}
    for stijging, na in prijsstijgingen(reeks):
        for aid, w in aircos:
            gekozen = []
            for k in range(1, AIRCO_VENSTER + 1):
                q = stijging - k * KWARTIER
                if q not in prijs or prijs[q] > na * (1 - AIRCO_VERSCHIL):
                    continue
                if q >= _q(nu) and kamer.get(q, 0.0) < w:
                    continue
                gekozen.append(q)
                if len(gekozen) == AIRCO_KWARTIEREN:
                    break
            if len(gekozen) < 2:
                continue
            for q in gekozen:
                kamer[q] = kamer.get(q, 0.0) - w
                if q >= _q(nu):
                    uit.setdefault(aid, {})[q] = w
    return uit


class SamenMixin:
    def _samen_init(self):
        self.auto_plan_w = {}       # {q: W} van het laadplan
        self._bat_eerst = {}        # {q: W} van de batterij als die eerst mag kiezen
        self._volgorde_t = 0.0
        self._auto_bezig, self._bat_bezig = {}, 0   # het kwartier dat al begonnen is, wordt afgemaakt
        self._kamer_cache = None
        self._airco_plan_cache = None

    def samen_aan(self):
        return bool(self.settings.get("samen_plannen", True))

    def _samen_reset(self):
        self._auto_bezig, self._bat_bezig = {}, 0
        self._kamer_cache = self._airco_plan_cache = None
        self._volgorde_t = 0.0

    # ---------------------------------------------------------------- kamer per kwartier
    def _doel_op(self, q, nu):
        """Piekdoel in kwartier q. De slimme verhoging geldt alleen voor de maand van de piek die er al staat."""
        if datetime.fromtimestamp(q).strftime("%Y-%m") != datetime.fromtimestamp(nu).strftime("%Y-%m"):
            return self.settings["doel_w"]
        return self.doel_w(nu)

    def samen_kamer(self, nu):
        """{q: vrij vermogen (W) naast het verwachte huisverbruik} en {q: huisverbruik (W)}."""
        s, q0 = self.settings, _q(nu)
        sleutel = (q0, s["doel_w"], self.doel_w(nu), s["marge_w"], s["batterij_reserve_w"])
        c = self._kamer_cache
        if c and c[0] == sleutel and nu - c[1] < 300:
            return c[2], c[3]
        kamer, huis, zon = {}, {}, {}
        for i in range(KAMER_UREN * 4):
            q = q0 + i * KWARTIER
            uur = q // 3600 * 3600
            if uur not in zon:
                try:
                    zon[uur] = max(self.zon_kwh_tussen(max(uur, nu), uur + 3600) or 0.0, 0.0) * 1000
                except Exception:  # noqa: BLE001
                    zon[uur] = 0.0
            huis[q] = self.huis_kwh_op(q, nu) * 4000
            # Zon telt maar half mee: één wolk en ze is weg.
            belast = max(huis[q] * HUIS_SPELING - zon[uur] / 2, 0.0)
            kamer[q] = max(self._doel_op(q, nu) - s["marge_w"] - s["batterij_reserve_w"] - belast, 0.0)
        self._kamer_cache = (sleutel, nu, kamer, huis)
        return kamer, huis

    # ---------------------------------------------------------------- auto
    def _auto_extra_w(self):
        # Zelfde regel als bij het laden zelf: minimumstroom mag tot net onder het echte doel.
        return self.settings["marge_w"] + self.settings["batterij_reserve_w"] - 100

    def samen_auto(self, nu, kandidaten, nodig_wh):
        """Kwartieren voor het laadplan: (gesorteerde kwartieren, past alles?)."""
        kamer, _ = self.samen_kamer(nu)
        # Een begonnen kwartier wordt afgemaakt: anders start en stopt de laadpaal bij elk nieuw batterij-% van de auto.
        q0 = _q(nu)
        bezig = self._auto_bezig.get(q0) if any(q == q0 for _, q in kandidaten) else None
        vast_wh = min((bezig or 0.0) * _uren(q0, nu), nodig_wh)

        def kies(k):
            lijst = [(p, q) for p, q in kandidaten if bezig is None or q != q0]
            w, wh, past = auto_verdelen(lijst, nodig_wh - vast_wh, k, self.lp_min_w(), self.lp_max_w(), nu,
                                        self._auto_extra_w())
            if bezig is not None:
                w[q0] = bezig
            return w, wh + vast_wh, past
        auto = kies(kamer)
        if nu - self._volgorde_t >= 60:
            self._volgorde_t = nu
            try:
                self._bat_eerst = self._volgorde_bepalen(nu, kandidaten, kamer, auto, kies)
            except Exception as e:  # noqa: BLE001
                log.info("Samen plannen, volgorde: %s", e)
                self._bat_eerst = {}
        if self._bat_eerst:
            na = kies(self._min(kamer, self._bat_eerst))
            if na[1] >= auto[1] - 50 and na[2] >= auto[2]:
                auto = na
        self.auto_plan_w = auto[0]
        self._auto_bezig = {q0: auto[0][q0]} if q0 in auto[0] else {}
        return sorted(auto[0]), auto[2]

    @staticmethod
    def _min(kamer, *lasten):
        uit = dict(kamer)
        for last in lasten:
            for q, w in (last or {}).items():
                if q in uit:
                    uit[q] = max(uit[q] - w, 0.0)
        return uit

    def _volgorde_bepalen(self, nu, kandidaten, kamer, auto, kies):
        """Kiest de batterij beter eerst? Alleen als de auto dan even veel kan laden en het samen goedkoper is."""
        s = self.settings
        if not s.get("bat_netladen") or not s.get("bat_slim", True) or self.soc is None or not auto[0]:
            return {}
        reeks, grens_van = self._bat_reeks(nu), self._bat_grens(nu)
        prijs, auto_prijs = dict(reeks), {q: min(p, 2.0) for p, q in kandidaten}

        def waarde(auto_w, plan):
            kost = sum(w / 1000 * _uren(q, nu) * auto_prijs[q] for q, w in auto_w.items())
            if not plan:
                return -kost
            kwh = {q: w / 4000 for q, w in plan["w"].items()}
            deel = plan["kwh_alle"] / max(sum(kwh.values()), 0.01)
            return (plan["waarde"] - kost
                    - sum(k * deel * (prijs[q] + s.get("bat_slijtage", 0.0)) for q, k in kwh.items()))
        _, na_auto, _ = self._bat_plan(nu, reeks, grens_van, self._min(kamer, auto[0]))
        _, eerst, _ = self._bat_plan(nu, reeks, grens_van, kamer)
        if not eerst:
            return {}
        auto_na = kies(self._min(kamer, eerst["w"]))
        if auto_na[1] < auto[1] - 50 or auto_na[2] < auto[2]:
            return {}
        # Eenmaal gekozen blijft het zo tot de andere volgorde duidelijk beter is (niet telkens wisselen).
        winst = waarde(auto_na[0], eerst) - waarde(auto[0], na_auto)
        return eerst["w"] if winst > (-0.02 if self._bat_eerst else 0.05) else {}

    def auto_verwacht(self, nu):
        """{q: W} dat de auto naar verwachting van het net laadt: het laadplan, en ook laden buiten het plan
        (Snel, onder het minimum, of Slim onder je prijsgrens), zodat de batterij daar niet op rekent."""
        s = self.settings
        plan = {q: self.auto_plan_w[q] for q in self.plan_kwartieren if q in self.auto_plan_w}
        if not s["actief"] or not self.lp_gekoppeld() or not self.lp_verbonden or s["lp_modus"] == "uit":
            return {} if s["lp_modus"] == "uit" else plan
        kamer, _ = self.samen_kamer(nu)
        wagen, soc = self.voertuig(), self.auto_soc
        cap = wagen["capaciteit_kwh"] * 1000 / 0.9 if wagen else 0
        onder_min = bool(wagen and soc is not None and soc < wagen["min_soc"])
        tijden = [(q, p) for q, p in self._bat_reeks(nu)]
        if s["lp_modus"] == "snel" or onder_min:
            kies = [q for q, _ in tijden]
            tot = wagen["max_soc"] if wagen and s["lp_modus"] == "snel" else wagen["min_soc"] if wagen else 100
        elif s["lp_modus"] == "slim":
            kies = [q for q, p in tijden if p <= s["lp_prijsgrens"] and q not in plan]
            tot = wagen["max_soc"] if wagen else 100
        else:
            return plan
        if wagen and soc is not None:
            rest = max(tot - soc, 0) / 100 * cap
        elif self.lp_aan and (self.lp_w or 0) < 100:
            rest = 0  # de laadpaal staat aan maar de auto neemt niets: vol
        else:
            rest = s["lp_plan_kwh"] * 1000
        uit = {} if s["lp_modus"] == "snel" else dict(plan)
        rest -= sum(w * _uren(q, nu) for q, w in uit.items())
        # In tijdsvolgorde (niet op prijs): zo laadt hij dan ook echt.
        extra, _, _ = auto_verdelen([(i, q) for i, q in enumerate(kies) if q not in uit], rest, kamer,
                                    self.lp_min_w(), self.lp_max_w(), nu, self._auto_extra_w())
        # Kwartieren waar hij niet onder het doel past, wacht de laadpaal: daar mag de batterij wel laden.
        uit.update({q: w for q, w in extra.items() if kamer.get(q, 0.0) + self._auto_extra_w() >= self.lp_min_w()})
        return uit

    def samen_auto_grens(self, nu):
        """Deelt de auto dit kwartier met de batterij, dan het afgesproken vermogen (W); anders None."""
        q = _q(nu)
        if not self.samen_aan() or self.settings["lp_modus"] == "snel" or q not in self.auto_plan_w:
            return None
        if not self.settings.get("bat_netladen") or q not in ((self.bat_laad_plan or {}).get("w") or {}):
            return None
        a = self.lp_w_per_a()
        return max(math.ceil(self.auto_plan_w[q] / a) * a, self.lp_min_w())  # hele ampères, naar boven

    # ---------------------------------------------------------------- batterij
    def samen_kamer_batterij(self, nu):
        """Wat er naast huis en auto nog vrij is. Een kwartier delen met de auto loont pas vanaf BAT_DEEL_W, en de
        batterij komt er niet halverwege bij: dat zou alleen starten, stoppen en even boven je doel gaan geven."""
        auto, q0 = self.auto_verwacht(nu), _q(nu)
        kamer = self._min(self.samen_kamer(nu)[0], auto)
        for q in auto:
            if kamer.get(q, 0.0) < BAT_DEEL_W or (q == q0 and nu - q0 > 90 and self._bat_bezig != q0):
                kamer[q] = 0.0
        return kamer

    # ---------------------------------------------------------------- airco's
    def airco_plan(self, nu):
        """{airco-id: {q: extra W}}: voorverwarmen/voorkoelen vlak voor de dure uren (hoogstens om de 2 min herrekend)."""
        c = self._airco_plan_cache
        if c and nu - c[0] < 120 and c[2] == _q(nu):
            return c[1]
        uit = {}
        s = self.settings
        if self.samen_aan() and s.get("samen_airco", True) and s["actief"] and not self.vakantie_aan():
            aircos = [(m["id"], max(0.5 * (m.get("schatting_w") or 1000), 200.0)) for m in self._aircos()
                      if m.get("slim") and m.get("zon_graden")
                      and (self.airco_info.get(m["id"]) or {}).get("modus") in ("heat", "cool")]
            if aircos:
                self.bat_laad_kwartieren(nu)  # werkt bat_laad_plan bij
                kamer = self._min(self.samen_kamer_batterij(nu), (self.bat_laad_plan or {}).get("w"))
                reeks = [(q, self.allin(p)) for q, p in self.prijzen.reeks(_q(nu) - 3 * 3600, nu + 36 * 3600)]
                uit = aircos_verdelen(aircos, reeks, kamer, nu)
        self._airco_plan_cache = (nu, uit, _q(nu))
        return uit

    # ---------------------------------------------------------------- dashboard
    def samen_overzicht(self, nu, uren=30):
        """Per kwartier: huis, auto, batterij en airco's (W), met de prijs en het piekdoel."""
        with self.lock:
            if not self.samen_aan():
                return {"aan": False}
            _, huis = self.samen_kamer(nu)
            laad = self.bat_laad_kwartieren(nu)
            soc_ok = self.soc is not None and self.soc < self.bat_doel_effectief(nu)[0]
            bat = ((self.bat_laad_plan or {}).get("w") or {}) if laad and soc_ok else {}
            auto, airco = self.auto_verwacht(nu), self.airco_plan(nu)
            rijen = []
            for q, p in self._bat_reeks(nu):
                if q >= nu + uren * 3600:
                    break
                rijen.append({"q": q, "prijs": round(p, 4), "huis": round(huis.get(q, 0)), "auto": round(auto.get(q, 0)),
                              "bat": round(bat.get(q, 0)), "airco": round(sum(a.get(q, 0) for a in airco.values())),
                              "doel": self._doel_op(q, nu)})
            hoogste = max(rijen, key=lambda r: r["huis"] + r["auto"] + r["bat"] + r["airco"], default=None)
            namen = {m["id"]: m["naam"] for m in self._aircos()}
            return {"aan": True, "kwartieren": rijen,
                    "hoogste": {"q": hoogste["q"], "doel": hoogste["doel"],
                                "w": sum(hoogste[k] for k in ("huis", "auto", "bat", "airco"))} if hoogste else None,
                    "auto_kwh": round(sum(r["auto"] * _uren(r["q"], nu) for r in rijen) / 1000, 1),
                    "bat_kwh": (self.bat_laad_plan or {}).get("kwh_alle") if bat else 0,
                    "aircos": [{"naam": namen.get(i, "Airco"), "modus": (self.airco_info.get(i) or {}).get("modus"),
                                "kwartieren": sorted(k)} for i, k in airco.items()]}
