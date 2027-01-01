"""
Nachtcontrole: vergeten airco's uitzetten.

Elke nacht op een vast uur kijkt Kwartiermeester welke ingestelde airco's (climate) nog aan staan en zet die uit.
Hij kijkt daarna na of ze echt uit gingen en probeert het anders opnieuw (wifi- en cloudairco's missen al eens iets).

Eén keer per nacht: zodra een airco uit is (of al uit was), blijft hij er die nacht af. Zet je hem daarna zelf
weer aan, dan blijft hij aan.
"""
import logging
import re
from datetime import datetime, timedelta

log = logging.getLogger("capaciteit")

VENSTER_S = 3600     # zo lang na het ingestelde uur nog proberen (herstart, airco even onbereikbaar)
OPNIEUW_S = 300      # zo lang wachten voor een nieuwe poging: cloudairco's melden hun stand soms minuten later
MAX_POGINGEN = 3
ONLEESBAAR = ("", "unavailable", "unknown", "none")


def uur_geldig(w):
    return bool(re.match(r"^([01]\d|2[0-3]):[0-5]\d$", str(w or "")))


def laatste_moment(nu, hhmm):
    """Het laatste tijdstip (ts) waarop het hhmm was, vandaag of gisteren."""
    u, m = (int(x) for x in hhmm.split(":"))
    d = datetime.fromtimestamp(nu).replace(hour=u, minute=m, second=0, microsecond=0)
    if d.timestamp() > nu:
        d -= timedelta(days=1)
    return d.timestamp()


def opsomming(namen):
    return namen[0] if len(namen) == 1 else ", ".join(namen[:-1]) + " en " + namen[-1]


class NachtMixin:
    def _nacht_init(self):
        # moment = ts van de controle; klaar = afgerond; aircos = id → {naam, status, pogingen, t}
        # status: bezig | uitgezet | was_uit | mislukt | onbereikbaar | test
        self.nacht = {}

    def _nacht_herstel(self, st):
        self.nacht = st if isinstance(st, dict) else {}

    def _nacht_overslaan(self, nu):
        """Na het aanzetten of verschuiven van het uur: een uur dat net voorbij is telt pas vanaf morgen."""
        uur = self.settings.get("airco_nacht_uur")
        if uur_geldig(uur):
            self.nacht = {"moment": laatste_moment(nu, uur), "klaar": True, "aircos": {}}

    def nacht_bezig(self, airco_id):
        """Zijn we deze airco aan het uitzetten? Dan mag slim sturen er niet aan komen."""
        n = self.nacht
        return not n.get("klaar", True) and (n["aircos"].get(airco_id) or {}).get("status") == "bezig"

    def _nacht_controle(self, nu):
        s, n = self.settings, self.nacht
        if not s.get("airco_nacht") or not s["actief"] or not uur_geldig(s.get("airco_nacht_uur")):
            if not n.get("klaar", True):
                n["klaar"] = True  # onderweg uitgezet: niets meer doen
            return
        moment = laatste_moment(nu, s["airco_nacht_uur"])
        if nu - moment < VENSTER_S:
            if n.get("moment") != moment:
                n = self.nacht = {"moment": moment, "klaar": False, "aircos": {}}
        elif n.get("klaar", True):
            return
        if n["klaar"]:
            return
        voorbij = nu - n["moment"] >= VENSTER_S
        open_ = 0
        for m in self._aircos():
            if not m.get("nacht_uit", True):
                continue
            r = n["aircos"].setdefault(m["id"], {"naam": m["naam"], "status": "bezig", "pogingen": 0, "t": 0.0})
            if r["status"] == "bezig":
                self._nacht_airco(m, r, nu, voorbij)
            open_ += r["status"] == "bezig"
        if not open_:
            n["klaar"] = True
            self._nacht_melden()

    def _nacht_airco(self, m, r, nu, voorbij):
        try:
            st = self.ha.toestand(m["aan_entiteit"])
            stand = str(st.get("state") or "").lower()
        except Exception as e:  # noqa: BLE001
            log.info("Nachtcontrole: airco %s lezen: %s", m["naam"], e)
            stand = ""
        if stand == "off":
            r["status"] = "uitgezet" if r["pogingen"] else "was_uit"
            if r["pogingen"]:
                self.gebeurtenis(f"Airco {m['naam']}: stond nog aan, uitgezet door de nachtcontrole")
            return
        if stand in ONLEESBAAR:
            if voorbij:
                r["status"] = "mislukt" if r["pogingen"] else "onbereikbaar"
                self.gebeurtenis(f"Airco {m['naam']}: niet bereikbaar tijdens de nachtcontrole")
            return
        if self.ha.droog:
            r["status"] = "test"
            self.gebeurtenis(f"Testmodus: airco {m['naam']} staat nog aan, de nachtcontrole zou hem nu uitzetten")
            return
        if r["pogingen"] and nu - r["t"] < OPNIEUW_S and not voorbij:
            return
        if r["pogingen"] >= MAX_POGINGEN or voorbij:
            r["status"] = "mislukt"
            self.gebeurtenis(f"Airco {m['naam']}: uitzetten door de nachtcontrole is niet gelukt")
            return
        r.update(pogingen=r["pogingen"] + 1, t=nu)
        a = self.airco.get(m["id"]) or {}
        if a.get("geschreven") is not None and a.get("basis") is not None:
            # Slim sturen had de temperatuur verschoven: eerst jouw eigen graden terug, anders start hij morgen verkeerd
            try:
                self._airco_zet(m, a["basis"])
                a.update(geschreven=None, reden="", sinds=nu)
            except Exception as e:  # noqa: BLE001
                log.warning("Nachtcontrole: temperatuur van airco %s terugzetten mislukt: %s", m["naam"], e)
        try:
            if "off" in ((st.get("attributes") or {}).get("hvac_modes") or []):
                self.ha.dienst("climate", "set_hvac_mode", {"entity_id": m["aan_entiteit"], "hvac_mode": "off"})
            else:
                self.ha.dienst("climate", "turn_off", {"entity_id": m["aan_entiteit"]})
        except Exception as e:  # noqa: BLE001
            log.warning("Nachtcontrole: airco %s uitzetten mislukt: %s", m["naam"], e)

    def _nacht_melden(self):
        per = {}
        for r in self.nacht["aircos"].values():
            per.setdefault(r["status"], []).append(r["naam"])
        uit, fout = per.get("uitgezet"), per.get("mislukt")
        if fout:
            self.melding("airco", "⚠️ Airco staat misschien nog aan",
                         f"Uitzetten lukte niet: {opsomming(fout)}. Kijk het even na."
                         + (f" Wel uitgezet: {opsomming(uit)}." if uit else ""), wacht_s=0)
        elif uit:
            self.melding("airco", "🌙 Vergeten airco uitgezet" if len(uit) == 1 else "🌙 Vergeten airco's uitgezet",
                         f"{opsomming(uit)} {'stond' if len(uit) == 1 else 'stonden'} nog aan en "
                         f"{'is' if len(uit) == 1 else 'zijn'} nu uit.", wacht_s=0)

    def nacht_status(self):
        s, n = self.settings, self.nacht
        per = {}
        for r in (n.get("aircos") or {}).values():
            per.setdefault(r["status"], []).append(r["naam"])
        return {"aan": bool(s.get("airco_nacht")), "uur": s.get("airco_nacht_uur"), "beheer": bool(s["actief"]),
                "aantal": sum(1 for m in self._aircos() if m.get("nacht_uit", True)),
                "laatst": {"ts": n["moment"], "klaar": n["klaar"], **per} if n.get("aircos") else None}
