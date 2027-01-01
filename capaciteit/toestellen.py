"""
Verbruik en kost per toestel.

Elke stap telt Kwartiermeester per toestel met een vermogenssensor (slimme stekker) hoeveel het verbruikt. Airco's
zonder meter tellen mee met hun geschat vermogen. De dagtotalen staan bij de kosten van die dag (tabel kosten, sleutel
'toestellen'), zodat ze vanzelf in de back-up zitten.

Wat kost een kWh op dat moment? Elk toestel krijgt dezelfde verdeling als het hele huis (met de auto erbij):
  - van het net: de all-in prijs van dat kwartier;
  - uit de batterij: wat de stroom in de batterij gemiddeld kostte om te laden (zon gratis, netladen aan de prijs van toen);
  - rechtstreeks van de zon: gratis.
"""
import logging
import time
from datetime import datetime, timedelta

log = logging.getLogger("capaciteit")

RENDEMENT = 0.9   # van elke geladen kWh komt er zoveel terug uit de batterij
MAANDEN_TERUG = 13
VELDEN = ("kwh", "eur", "vol_eur", "zon_kwh", "batt_kwh", "net_kwh", "geschat_kwh")


class ToestelMixin:
    def _toestel_init(self):
        self.batt_stroom_eur = None   # gemiddelde kost (€/kWh) van de stroom die nu in de batterij zit

    def _toestel_herstel(self, waarde):
        self.batt_stroom_eur = float(waarde) if isinstance(waarde, (int, float)) else None

    def _batt_stroom_begin(self, nu):
        """Eerste keer: schatten uit de voorbije twee weken (aandeel netladen × gemiddelde netprijs)."""
        kost = laad = 0.0
        for d in self.db.kosten_dagen((datetime.fromtimestamp(nu) - timedelta(days=14)).strftime("%Y-%m-%d")):
            laad += d.get("batt_laad_kwh") or 0.0
            if (d.get("afname_kwh") or 0) > 0:
                kost += (d.get("batterij_net_kwh") or 0.0) * (d.get("afname_eur") or 0.0) / d["afname_kwh"]
        return kost / laad / RENDEMENT if laad > 1 else 0.0

    def _batt_stroom_bijwerken(self, nu, h, sv, prijs):
        if self.batt_stroom_eur is None:
            self.batt_stroom_eur = self._batt_stroom_begin(nu)
        laad = max(sv["batterij"], 0) * h
        if laad <= 0 or prijs is None:
            return
        cap = self.settings.get("batterij_capaciteit_kwh") or 10.0
        inhoud = max(50.0 if self.soc is None else self.soc, 5.0) / 100 * cap
        kost = min(sv["net_naar_batterij"] * h, laad) * prijs / RENDEMENT
        self.batt_stroom_eur = (self.batt_stroom_eur * inhoud + kost) / (inhoud + laad)

    def _toestellen_tellen(self, nu, h, sv, prijs):
        """Eén stap bijtellen. h = duur × W → kWh, sv = stroomverdeling()."""
        self._batt_stroom_bijwerken(nu, h, sv, prijs)
        verbruik = sv["verbruik"]
        # geen gemeten verbruik terwijl er een toestel draait: er vloeit dan enkel eigen stroom (bv. zon zonder PV-meter)
        net = sv["van"]["net"] / verbruik if verbruik > 0 else 0.0
        batt = sv["van"]["batterij"] / verbruik if verbruik > 0 else 0.0
        per = self.kosten.setdefault("toestellen", {})
        for t in sv["toestellen"]:
            kwh = t["w"] * h
            r = per.setdefault(t["id"], {k: 0.0 for k in VELDEN})
            r["naam"], r["airco"] = t["naam"], bool(t.get("airco"))
            r["kwh"] += kwh
            r["net_kwh"] += kwh * net
            r["batt_kwh"] += kwh * batt
            r["zon_kwh"] += kwh * max(1 - net - batt, 0.0)
            if t.get("geschat"):
                r["geschat_kwh"] += kwh
            if prijs is not None:
                r["eur"] += kwh * (net * prijs + batt * self.batt_stroom_eur)
                r["vol_eur"] += kwh * prijs

    def toestellen_overzicht(self):
        """Per maand (nieuwste eerst) wat elk toestel verbruikte en kostte, het duurste eerst."""
        with self.lock:
            self._kosten_bewaren()
            s = self.settings
            namen = {x["id"]: x["naam"] for lijst in ("taken", "meetpunten", "verbruikers") for x in s.get(lijst) or []}
            zonder = [v["naam"] for v in s.get("verbruikers") or [] if not v.get("vermogen_sensor")]
            zonder += [t["naam"] for t in s.get("taken") or [] if not t.get("vermogen_sensor")]
            eerste = (datetime.fromtimestamp(time.time()).replace(day=1) - timedelta(days=31 * MAANDEN_TERUG)).strftime("%Y-%m-01")
            dagen = [d for d in self.db.kosten_dagen(eerste) if d.get("toestellen")]
        maanden = {}
        for d in dagen:
            m = maanden.setdefault(d["dag"][:7], {"sinds": d["dag"], "per": {}})
            for tid, r in d["toestellen"].items():
                naam = namen.get(tid) or r.get("naam") or "Toestel"
                # op naam samen: een toestel dat verwijderd en opnieuw toegevoegd werd, blijft één toestel
                x = m["per"].setdefault(naam.strip().lower(), {"naam": naam, "airco": False, **{k: 0.0 for k in VELDEN}})
                x["airco"] = x["airco"] or bool(r.get("airco"))
                for k in VELDEN:
                    x[k] += r.get(k) or 0.0
        uit = []
        for maand, m in sorted(maanden.items(), reverse=True)[:MAANDEN_TERUG]:
            rijen = sorted(m["per"].values(), key=lambda x: (-x["eur"], -x["kwh"]))
            uit.append({"maand": maand, "sinds": m["sinds"],
                        "toestellen": [{k: round(v, 3) if isinstance(v, float) else v for k, v in x.items()} for x in rijen],
                        "totaal": {k: round(sum(x[k] for x in rijen), 3) for k in VELDEN}})
        in_overzicht = {x["naam"].strip().lower() for m in uit[:1] for x in m["toestellen"]}
        return {"maanden": uit, "zonder_meter": [n for n in zonder if n.strip().lower() not in in_overzicht]}
