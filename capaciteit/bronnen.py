"""
Lokale bronnen: toestellen die Kwartiermeester rechtstreeks uitleest en stuurt, zonder Home Assistant.

Elke bron doet zich voor als een stukje Home Assistant: ze heeft entiteiten (sensor./number.) met een
toestand in hetzelfde formaat als de HA-API, en ze voert dezelfde diensten uit (number.set_value,
huawei_solar.forcible_charge, …). Zo hoeft de regellogica niet te weten of een waarde uit Home Assistant
of rechtstreeks van het toestel komt.

Enkel Python-standaardbibliotheek.
"""
import logging
import socket
import struct
import threading
import time

log = logging.getLogger("kwartiermeester")


class ModbusFout(RuntimeError):
    pass


class ModbusTCP:
    """Kleine Modbus TCP-client (functies 3, 6 en 16), thread-safe, met automatisch herverbinden."""

    def __init__(self, host, poort=502, unit=1, timeout=5.0, wacht_na_verbinden=1.0):
        self.host, self.poort, self.unit = host, int(poort), int(unit)
        self.timeout, self.wacht_na_verbinden = timeout, wacht_na_verbinden
        self.sock = None
        self.tid = 0
        self.lock = threading.Lock()

    def sluiten(self):
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass
        self.sock = None

    def _verbinden(self):
        if self.sock is None:
            self.sock = socket.create_connection((self.host, self.poort), timeout=self.timeout)
            self.sock.settimeout(self.timeout)
            if self.wacht_na_verbinden:
                time.sleep(self.wacht_na_verbinden)  # Huawei: SDongle/omvormer antwoordt niet meteen na verbinden

    def _lees_exact(self, n):
        data = b""
        while len(data) < n:
            stuk = self.sock.recv(n - len(data))
            if not stuk:
                raise ConnectionError("verbinding gesloten door het toestel")
            data += stuk
        return data

    def _vraag(self, pdu):
        with self.lock:
            for poging in range(2):
                try:
                    self._verbinden()
                    self.tid = (self.tid + 1) & 0xFFFF
                    self.sock.sendall(struct.pack(">HHHB", self.tid, 0, len(pdu) + 1, self.unit) + pdu)
                    while True:
                        tid, _proto, lengte, _unit = struct.unpack(">HHHB", self._lees_exact(7))
                        antwoord = self._lees_exact(lengte - 1)
                        if tid == self.tid:
                            break  # oude antwoorden (na een time-out) overslaan
                    if antwoord[0] & 0x80:
                        code = antwoord[1] if len(antwoord) > 1 else 0
                        raise ModbusFout(f"Modbus-fout {code:#04x} op functie {pdu[0]}"
                                         + (" (geen toegang of register bestaat niet)" if code == 2 else ""))
                    return antwoord
                except ModbusFout:
                    raise
                except (OSError, ConnectionError, struct.error) as e:
                    self.sluiten()
                    if poging:
                        raise ModbusFout(f"{self.host}:{self.poort} niet bereikbaar: {e}") from None

    def lees(self, adres, aantal):
        a = self._vraag(struct.pack(">BHH", 3, adres, aantal))
        if len(a) < 2 or a[1] != aantal * 2:
            raise ModbusFout(f"onverwacht antwoord bij lezen van {adres}")
        return list(struct.unpack(f">{aantal}H", a[2:2 + aantal * 2]))

    def schrijf(self, adres, waarden):
        if len(waarden) == 1:
            self._vraag(struct.pack(">BHH", 6, adres, waarden[0] & 0xFFFF))
        else:
            self._vraag(struct.pack(f">BHHB{len(waarden)}H", 16, adres, len(waarden), len(waarden) * 2,
                                    *[w & 0xFFFF for w in waarden]))


def _u32(r):
    return (r[0] << 16) | r[1]


def _i32(r):
    v = _u32(r)
    return v - (1 << 32) if v & 0x80000000 else v


def _woorden32(v):
    v = int(v) & 0xFFFFFFFF
    return [v >> 16, v & 0xFFFF]


# Registers van een Huawei SUN2000 met LUNA2000-batterij en DTSU666-meter (zoals huawei-solar-lib ze gebruikt).
REG_PV = 32064                 # I32 W  ingangsvermogen zonnepanelen
REG_AC = 32080                 # I32 W  actief vermogen omvormer
REG_METER = 37113              # I32 W  netmeter, + = injectie
REG_SOC = 37760                # U16 /10 %
REG_BATT = 37765               # I32 W  + = laden
REG_BATT_MAX_LADEN_CAP = 37046     # U32 W  (wat de batterij aankan)
REG_BATT_MAX_ONTLADEN_CAP = 37048  # U32 W
REG_MAX_LADEN = 47075          # U32 W  schrijfbaar
REG_MAX_ONTLADEN = 47077       # U32 W  schrijfbaar
REG_GEDWONGEN_DUUR = 47083     # U16 min
REG_GEDWONGEN_OPDRACHT = 47100  # U16 0 stop, 1 laden, 2 ontladen
REG_GEDWONGEN_DOEL = 47246     # U16 0 = op tijd, 1 = tot SOC
REG_GEDWONGEN_LAAD_W = 47247   # U32
REG_GEDWONGEN_ONTLAAD_W = 47249  # U32
REG_NETLADEN_W = 47242         # U32 W  maximaal laadvermogen van het net
REG_NETLADEN_MAX = 47244       # U32 W
REG_APC = 47415                # U16 actief-vermogenregeling
REG_APC_W = 47416              # I32
REG_APC_PCT = 47418            # I16

APC_NAMEN = {0: "Unlimited", 1: "DI active scheduling", 5: "Zero power grid connection",
             6: "Power-limited grid connection (W)", 7: "Power-limited grid connection (%)"}


class HuaweiLokaal:
    """Huawei SUN2000 + LUNA2000 rechtstreeks via Modbus TCP (SDongle op poort 502, of de omvormer zelf)."""

    APPARAAT = "huawei_lokaal"
    VOORVOEGSEL = "huawei_lokaal_"
    VERS_S = 3.0          # metingen zo lang hergebruiken
    INSTELLING_VERS_S = 600.0

    # entiteit -> (naam, eenheid)
    ENTITEITEN = {
        "sensor.huawei_lokaal_input_power": ("Zonnepanelen (Huawei lokaal)", "W"),
        "sensor.huawei_lokaal_active_power": ("Omvormer vermogen (Huawei lokaal)", "W"),
        "sensor.huawei_lokaal_power_meter_active_power": ("Netmeter (Huawei lokaal)", "W"),
        "sensor.huawei_lokaal_batteries_state_of_capacity": ("Batterijpercentage (Huawei lokaal)", "%"),
        "sensor.huawei_lokaal_batteries_charge_discharge_power": ("Batterij laden/ontladen (Huawei lokaal)", "W"),
        "sensor.huawei_lokaal_active_power_control_mode": ("Actief vermogen regelmodus (Huawei lokaal)", None),
        "number.huawei_lokaal_batteries_maximum_charging_power": ("Maximaal laadvermogen (Huawei lokaal)", "W"),
        "number.huawei_lokaal_batteries_maximum_discharging_power": ("Maximaal ontlaadvermogen (Huawei lokaal)", "W"),
        "number.huawei_lokaal_batteries_grid_charge_maximum_power": ("Maximaal laadvermogen van het net (Huawei lokaal)", "W"),
    }
    # Wat Kwartiermeester standaard gebruikt als deze bron ingesteld is
    STANDAARD = {
        "entiteit_net": "sensor.huawei_lokaal_power_meter_active_power",
        "entiteit_batterij": "sensor.huawei_lokaal_batteries_charge_discharge_power",
        "entiteit_batterij_soc": "sensor.huawei_lokaal_batteries_state_of_capacity",
        "entiteit_batterij_max_laden": "number.huawei_lokaal_batteries_maximum_charging_power",
        "entiteit_batterij_max_ontladen": "number.huawei_lokaal_batteries_maximum_discharging_power",
    }
    STANDAARD_PV = "sensor.huawei_lokaal_input_power"

    NUMMERS = {  # entiteit -> (register, register met het maximum)
        "number.huawei_lokaal_batteries_maximum_charging_power": (REG_MAX_LADEN, REG_BATT_MAX_LADEN_CAP),
        "number.huawei_lokaal_batteries_maximum_discharging_power": (REG_MAX_ONTLADEN, REG_BATT_MAX_ONTLADEN_CAP),
        "number.huawei_lokaal_batteries_grid_charge_maximum_power": (REG_NETLADEN_W, REG_NETLADEN_MAX),
    }

    def __init__(self, host, poort=502, unit=1, client=None):
        self.client = client or ModbusTCP(host, poort, unit)
        self.host = host
        self.waarden = {}       # entiteit -> waarde (None = niet leesbaar)
        self.maxima = {}        # entiteit -> max
        self.gelezen = 0.0
        self.instellingen_gelezen = 0.0
        self.fout = None
        self.lock = threading.Lock()

    # ---------------------------------------------------------------- lezen
    def eigen(self, entiteit):
        return isinstance(entiteit, str) and entiteit.split(".", 1)[-1].startswith(self.VOORVOEGSEL)

    def _blok(self, adres, aantal, fn):
        try:
            return fn(self.client.lees(adres, aantal))
        except ModbusFout as e:
            if "niet bereikbaar" in str(e):
                raise
            return None  # register bestaat niet (bv. geen batterij of meter)

    def _bijwerken(self, forceer=False):
        nu = time.time()
        with self.lock:
            if not forceer and nu - self.gelezen < self.VERS_S:
                return
            w = {}
            try:
                w["sensor.huawei_lokaal_input_power"] = self._blok(REG_PV, 2, _i32)
                w["sensor.huawei_lokaal_active_power"] = self._blok(REG_AC, 2, _i32)
                w["sensor.huawei_lokaal_power_meter_active_power"] = self._blok(REG_METER, 2, _i32)
                w["sensor.huawei_lokaal_batteries_state_of_capacity"] = self._blok(REG_SOC, 1, lambda r: r[0] / 10.0)
                w["sensor.huawei_lokaal_batteries_charge_discharge_power"] = self._blok(REG_BATT, 2, _i32)
                if forceer or nu - self.instellingen_gelezen > 60:
                    # instellingen veranderen zelden: minder vaak lezen
                    for ent, (reg, _m) in self.NUMMERS.items():
                        w[ent] = self._blok(reg, 2, _u32)
                    w["sensor.huawei_lokaal_active_power_control_mode"] = self._blok(
                        REG_APC, 1, lambda r: APC_NAMEN.get(r[0], f"mode {r[0]}"))
                    self.instellingen_gelezen = nu
                    if not self.maxima or nu - getattr(self, "_max_t", 0) > self.INSTELLING_VERS_S:
                        for ent, (_r, reg_max) in self.NUMMERS.items():
                            self.maxima[ent] = self._blok(reg_max, 2, _u32)
                        self._max_t = nu
                self.waarden.update(w)
                self.fout = None
            except ModbusFout as e:
                self.fout = str(e)
                self.waarden = {}
            self.gelezen = nu

    def toestand(self, entiteit):
        if entiteit not in self.ENTITEITEN:
            raise RuntimeError(f"HTTP 404 Not Found: {entiteit} bestaat niet bij de lokale Huawei-koppeling")
        self._bijwerken()
        naam, eenheid = self.ENTITEITEN[entiteit]
        waarde = self.waarden.get(entiteit)
        attr = {"friendly_name": naam}
        if eenheid:
            attr["unit_of_measurement"] = eenheid
        if entiteit.startswith("number."):
            attr.update({"min": 0, "max": self.maxima.get(entiteit) or 5000, "step": 1})
        return {"entity_id": entiteit, "state": "unavailable" if waarde is None else str(waarde), "attributes": attr}

    def alle_toestanden(self):
        self._bijwerken()
        # alleen entiteiten die het toestel echt heeft (bv. geen batterij = geen batterij-entiteiten)
        return [self.toestand(e) for e in self.ENTITEITEN
                if self.waarden.get(e) is not None or not self.waarden]

    # ---------------------------------------------------------------- sturen
    def eigen_dienst(self, domein, data):
        data = data or {}
        if domein == "huawei_solar":
            return data.get("device_id") == self.APPARAAT
        return domein == "number" and self.eigen(data.get("entity_id"))

    def _schrijf(self, adres, waarden):
        self.client.schrijf(adres, waarden)

    def dienst(self, domein, dienst, data):
        data = data or {}
        if domein == "number" and dienst == "set_value":
            ent = data["entity_id"]
            if ent not in self.NUMMERS:
                raise RuntimeError(f"{ent} is niet instelbaar")
            w = max(int(round(float(data["value"]))), 0)
            maxi = self.maxima.get(ent)
            if maxi:
                w = min(w, maxi)
            self._schrijf(self.NUMMERS[ent][0], _woorden32(w))
            self.waarden[ent] = w
            return []
        if domein != "huawei_solar":
            raise RuntimeError(f"dienst {domein}.{dienst} kan niet lokaal")
        if dienst in ("forcible_charge", "forcible_discharge"):
            duur = int(data.get("duration") or 0)
            if not 1 <= duur <= 1440:
                raise RuntimeError("duur moet tussen 1 en 1440 minuten liggen")
            vermogen = max(int(round(float(data.get("power") or 0))), 0)
            laden = dienst == "forcible_charge"
            self._schrijf(REG_GEDWONGEN_LAAD_W if laden else REG_GEDWONGEN_ONTLAAD_W, _woorden32(vermogen))
            self._schrijf(REG_GEDWONGEN_DUUR, [duur])
            self._schrijf(REG_GEDWONGEN_DOEL, [0])
            self._schrijf(REG_GEDWONGEN_OPDRACHT, [1 if laden else 2])
            return []
        if dienst == "stop_forcible_charge":
            self._schrijf(REG_GEDWONGEN_OPDRACHT, [0])
            self._schrijf(REG_GEDWONGEN_ONTLAAD_W, _woorden32(0))
            self._schrijf(REG_GEDWONGEN_DUUR, [0])
            self._schrijf(REG_GEDWONGEN_DOEL, [0])
            return []
        if dienst in ("set_zero_power_grid_connection", "reset_maximum_feed_grid_power"):
            self._schrijf(REG_APC, [5 if dienst == "set_zero_power_grid_connection" else 0])
            self._schrijf(REG_APC_W, _woorden32(0))
            self._schrijf(REG_APC_PCT, [0])
            self.instellingen_gelezen = 0  # meteen opnieuw inlezen
            return []
        raise RuntimeError(f"huawei_solar.{dienst} wordt lokaal (nog) niet ondersteund")
