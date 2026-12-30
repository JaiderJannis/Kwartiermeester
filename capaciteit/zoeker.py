"""
Automatisch zoeken naar laadpaal, wagens, prijssensor en zonnevoorspelling in Home Assistant.

Gebruikt één HA-template die elke entiteit teruggeeft met het apparaat, de fabrikant, het model
en de integratie waar ze bij hoort. Zo werkt het los van de taal van Home Assistant.
"""
import json
import re

SCHEIDING = "|~|"
DOMEINEN = ("sensor.", "number.", "switch.", "select.", "binary_sensor.")


def _apparaat_template(ids):
    """Kleine template: per entiteit het apparaat, de naam, fabrikant, model en integratie, als platte tekst."""
    lijst = ",".join("'" + i.replace("'", "") + "'" for i in ids)
    return (
        "{%- for e in [" + lijst + "] -%}"
        "{%- set d = device_id(e) -%}"
        "{%- if d -%}"
        "{%- set idf = device_attr(d, 'identifiers') -%}"
        "{{ e }}" + SCHEIDING + "{{ d }}" + SCHEIDING +
        "{{ device_attr(d, 'name_by_user') or device_attr(d, 'name') or '' }}" + SCHEIDING +
        "{{ device_attr(d, 'manufacturer') or '' }}" + SCHEIDING +
        "{{ device_attr(d, 'model') or '' }}" + SCHEIDING +
        "{{ ((idf | list | first) | list | first) if idf else '' }}|#|"
        "{%- endif -%}"
        "{%- endfor -%}"
    )


LAADPAAL_INTEGRATIES = {"alfen_wallbox", "alfen_modbus", "easee", "wallbox", "goecharger", "go_echarger",
                        "goe_charger", "zaptec", "peblar", "ocpp", "keba", "myenergi", "ohme", "webasto_unite",
                        "smappee", "evbox", "pod_point", "tesla_wall_connector", "nrgkick", "openwb"}
LAADPAAL_WOORDEN = r"(wallbox|laadpaal|charger|lader|charge_?point|eve_|alfen|easee|zaptec|peblar|go-?e|evse)"
AUTO_MERKEN = r"(smart|tesla|volkswagen|vw|bmw|mini|kia|hyundai|polestar|volvo|renault|peugeot|citro|opel|" \
              r"mercedes|audi|skoda|cupra|seat|byd|mg|nissan|ford|toyota|lexus|porsche|jaguar|fiat|xpeng|nio|zeekr|lynk)"
PRIJS_INTEGRATIES = {"nordpool", "nord_pool", "epex_spot", "entsoe", "energyzero", "frank_energie", "dynamic_energy_contract_calculator"}


def _score(tekst, plus, min_=()):
    s = 0
    for woord, w in plus:
        if re.search(woord, tekst):
            s += w
    for woord, w in min_:
        if re.search(woord, tekst):
            s -= w
    return s


def _beste(kandidaten, plus, min_=(), drempel=1):
    beste, beste_s = None, drempel - 1
    for k in kandidaten:
        s = _score((k["e"] + " " + (k.get("n") or "")).lower(), plus, min_)
        if s > beste_s:
            beste, beste_s = k, s
    return beste


def zoeken(entiteiten):
    """Geeft voorstellen terug: {'laadpaal': {...}, 'wagens': [...], 'prijs': .., 'zon_vandaag': .., 'zon_morgen': ..}."""
    per_apparaat = {}
    for e in entiteiten:
        per_apparaat.setdefault(e["d"], []).append(e)

    uit = {"laadpaal": None, "wagens": [], "prijs": None, "zon_vandaag": None, "zon_morgen": None}

    # ---- Laadpaal
    paal_apparaten = []
    for d, lijst in per_apparaat.items():
        info = " ".join([lijst[0]["dn"], lijst[0]["m"], lijst[0]["md"]]).lower()
        heeft_stroom = any(e["e"].startswith("number.") and e["u"] == "A" for e in lijst)
        if heeft_stroom and (lijst[0]["i"] in LAADPAAL_INTEGRATIES or re.search(LAADPAAL_WOORDEN, info)
                             or any(re.search(LAADPAAL_WOORDEN, e["e"]) for e in lijst)):
            paal_apparaten.append(lijst)
    if paal_apparaten:
        lijst = paal_apparaten[0]
        nummers = [e for e in lijst if e["e"].startswith("number.") and e["u"] == "A"]
        stroom = _beste(nummers,
                        [(r"socket_?1", 3), (r"max_?current|current_?limit|max_?stroom", 3),
                         (r"charg|laad", 2), (r"power_connector", 2), (r"dynamic", 1)],
                        [(r"safe|veilig", 6), (r"main|static|normal|installation|circuit", 4),
                         (r"phase|fase|l[123]\b", 2), (r"solar|comfort|green", 5)], drempel=-99)
        vermogen = _beste([e for e in lijst if e["e"].startswith("sensor.") and e["u"] in ("W", "kW")],
                          [(r"active_?power_?total|power_?total", 4), (r"socket_?1", 2), (r"power|vermogen", 1)],
                          [(r"_l[123]\b|phase|fase", 3), (r"max|limit", 3)], drempel=-99)
        verbonden = _beste([e for e in lijst if e["e"].startswith("binary_sensor.")],
                           [(r"plug|cable|kabel|vehicle|car_?connected|connected|aangesloten|verbonden", 3)],
                           [(r"login|api|update|problem|error", 5)], drempel=1) or \
            _beste([e for e in lijst if e["e"].startswith("sensor.") and e["u"] in ("", None)],
                   [(r"status_?code_?socket_?1", 5), (r"status|state|toestand", 2), (r"socket_?1", 1)],
                   [(r"login|api|firmware|uptime|tag|transaction|rfid", 5)], drempel=2)
        schakelaar = _beste([e for e in lijst if e["e"].startswith("switch.")],
                            [(r"charg|laden|start|enable_?charg", 3)],
                            [(r"phase|fase|auth|solar|plug_?and|rfid|lock|light|led|load_?balanc", 6)], drempel=3)
        fasen = _beste([e for e in lijst if e["e"].startswith("select.")
                        and any("1" in str(o) for o in e["o"]) and any("3" in str(o) for o in e["o"])],
                       [(r"phase|fase", 3)], drempel=3)
        max_a = None
        if stroom and stroom.get("mx"):
            try:
                max_a = int(float(stroom["mx"]))
            except (TypeError, ValueError):
                max_a = None
        uit["laadpaal"] = {
            "naam": lijst[0]["dn"] or "Laadpaal",
            "lp_entiteit_stroom": stroom["e"] if stroom else "",
            "lp_entiteit_vermogen": vermogen["e"] if vermogen else "",
            "lp_entiteit_verbonden": verbonden["e"] if verbonden else "",
            "lp_entiteit_schakelaar": schakelaar["e"] if schakelaar else "",
            "lp_entiteit_fasen": fasen["e"] if fasen else "",
            "lp_max_a": max_a,
            "lp_entiteit_veilige_stroom": next((e["e"] for e in lijst if e["e"].startswith("number.") and re.search(
                r"safe_?current|veilig\w*_?stroom|fallback_?current|failsafe", e["e"])), ""),
        }
        if fasen:
            opties = [str(o) for o in fasen["o"]]
            een = next((o for o in opties if re.search(r"\b1\b|one|single|een|één", o.lower())), None)
            drie = next((o for o in opties if re.search(r"\b3\b|three|drie", o.lower())), None)
            if een and drie:
                uit["laadpaal"]["lp_fasen_optie_1"], uit["laadpaal"]["lp_fasen_optie_3"] = een, drie
            else:
                uit["laadpaal"]["lp_entiteit_fasen"] = ""

    # ---- Wagens
    paal_ids = {l[0]["d"] for l in paal_apparaten}
    for d, lijst in per_apparaat.items():
        if d in paal_ids:
            continue
        info = " ".join([lijst[0]["dn"], lijst[0]["m"], lijst[0]["md"], lijst[0]["i"], str(d)]).lower()
        if re.search(r"huawei|luna|sun2000|iphone|ipad|pixel|galaxy|samsung sm|watch|phone|tablet", info):
            continue
        soc = _beste([e for e in lijst if e["e"].startswith("sensor.") and e["u"] == "%"],
                     [(r"state_?of_?charge|\bsoc\b|_soc|battery_?level|batterij_?niveau|batterijniveau|"
                       r"battery_?percent|charge_?level|laadniveau", 4), (r"battery|batterij|accu", 2)],
                     [(r"target|limit|doel|(^|[_.\s])(max|min)|health|12v|lv_|aux|signal|humidity", 5)], drempel=2)
        if not soc:
            continue
        merk = re.search(AUTO_MERKEN, info)
        heeft_auto_signalen = any(re.search(r"range|bereik|odometer|kilometer|mileage|tire|band|door|deur|"
                                            r"charging|laden|plug|cable|kabel", e["e"]) for e in lijst)
        if not (merk or heeft_auto_signalen):
            continue
        kabel = _beste([e for e in lijst if e["e"].startswith("binary_sensor.")],
                       [(r"plug|cable|kabel|charger_?connected|charging_?cable|aangesloten|connected", 4)],
                       [(r"(^|[_.\s])(door|deur|window|raam|lock|slot|trunk|update|problem)", 5)], drempel=3)
        bereik = _beste([e for e in lijst if e["e"].startswith("sensor.") and str(e["u"]).lower() in ("km", "mi")],
                        [(r"range|bereik|actieradius|reichweite|autonomie|remaining_?(distance|mileage)|resterend", 4),
                         (r"electric|ev_|elektrisch|battery|batterij", 1)],
                        [(r"odometer|kilometerstand|mileage_?total|total_?mileage|service|onderhoud|trip|rit|max", 5)], drempel=3)
        naam = lijst[0]["dn"] or re.sub(r"\s*(batterij\w*|battery\w*|soc|state of charge|laadniveau)\s*$", "",
                                        soc.get("n") or "", flags=re.I).strip() or "Auto"
        capaciteit = 62.0 if "smart" in info else 60.0
        uit["wagens"].append({"naam": naam[:40], "soc_entiteit": soc["e"],
                              "verbonden_entiteit": kabel["e"] if kabel else "",
                              "bereik_entiteit": bereik["e"] if bereik else "",
                              "km_entiteit": next((e["e"] for e in lijst if e["e"].startswith("sensor.") and str(e["u"]).lower() in ("km", "mi")
                                                   and re.search(r"odometer|kilometerstand|total_?mileage|mileage$|km_?stand", e["e"])), ""),
                              "laaddoel_entiteit": next((e["e"] for e in lijst if e["e"].startswith("number.") and re.search(
                                  r"target_?(soc|charge|battery)|charge_?limit|charging_?limit|laaddoel|laadlimiet|doel_?soc|max_?soc", e["e"])), ""),
                              "klimaat_entiteit": next((e["e"] for e in lijst if re.match(r"^(climate|switch|button)\.", e["e"]) and re.search(
                                  r"climat|klimaat|airco|hvac|precond|voorverwarm|pre_?heat|pre_?cool", e["e"])), ""),
                              "capaciteit_kwh": capaciteit, "min_soc": 20, "max_soc": 90, "apparaat": d})

    # ---- Prijssensor (reserve)
    prijs = [e for e in entiteiten if e["e"].startswith("sensor.") and re.search(r"/\s*(k|m)wh", str(e["u"]).lower())]
    prijs.sort(key=lambda e: (e["i"] not in PRIJS_INTEGRATIES,
                              not re.search(r"nordpool|epex|entsoe|price|prijs", e["e"]),
                              bool(re.search(r"average|avg|gemiddeld|min|max|tomorrow|morgen|next|volgend", e["e"])),
                              len(e["e"])))
    if prijs:
        uit["prijs"] = prijs[0]["e"]

    # ---- Zonnevoorspelling (Forecast.Solar / Solcast)
    kwh = [e for e in entiteiten if e["e"].startswith("sensor.") and e["u"] in ("kWh", "Wh")]
    vandaag = _beste(kwh, [(r"production_?today_?remaining|forecast_?remaining_?today|remaining_?today|"
                            r"rest_?vandaag|resterend", 5), (r"forecast|solcast|energy_?production|voorspel", 2)],
                     [(r"tomorrow|morgen|peak|power", 5)], drempel=5)
    morgen = _beste(kwh, [(r"production_?tomorrow|forecast_?tomorrow|energy_?tomorrow|morgen", 5),
                          (r"forecast|solcast|energy_?production|voorspel", 2)],
                    [(r"peak|power|day_?3|d3|remaining", 5)], drempel=5)
    # ---- Zonnepanelen nu (W): Huawei ingangsvermogen / PV-vermogen
    pv = _beste([e for e in entiteiten if e["e"].startswith("sensor.") and e["u"] in ("W", "kW")],
                [(r"input_?power|ingangsvermogen|pv_?power|pv_?vermogen|solar_?power|zonne\w*_?vermogen|"
                  r"zonnepanelen|productie|production_?now", 5), (r"omvormer|inverter", 2)],
                [(r"forecast|voorspel|peak|piek|max|limit|batter|meter|grid|net_|export|import|string|pv\d|"
                  r"_pv_\d|phase|fase|reactive|apparent|today|vandaag|tomorrow|morgen", 6)], drempel=5)
    uit["pv"] = pv["e"] if pv else None
    # ---- Energietellers (kWh, altijd stijgend): HomeWizard P1 en Huawei
    kwh_sens = [e for e in entiteiten if e["e"].startswith("sensor.") and e["u"] in ("kWh", "Wh", "MWh")]
    def _teller(patroon, weg=r"tarie|tariff|_t[12]\b|_l[123]\b|today|vandaag|dag|daily|day|month|maand|year|jaar|week|cost|kost"):
        k = [e for e in kwh_sens if re.search(patroon, e["e"]) and not re.search(weg, e["e"])]
        k.sort(key=lambda e: len(e["e"]))
        return k[0]["e"] if k else None
    uit["tellers"] = {
        "teller_afname": _teller(r"energ\w*_?import|import_?(energ|totaal|total)|totale?_?import|totaal_?afname|afname_?totaal"),
        "teller_injectie": _teller(r"energ\w*_?export|export_?(energ|totaal|total)|totale?_?export|totaal_?injectie|injectie_?totaal"),
        "teller_zon": _teller(r"total_?yield|totale_?opbrengst|accumulated_?yield|opbrengst_?totaal|pv_?total|totaal_?opgewekt"),
        "teller_batt_laad": _teller(r"batter\w*_?(total_?charge|totale_?lading|totaal_?geladen|geladen_?totaal)|total_?charge"),
        "teller_batt_ontlaad": _teller(r"batter\w*_?(total_?discharge|totale_?ontlading|totaal_?ontladen|ontladen_?totaal)|total_?discharge"),
    }
    # ---- Net: aparte afname- en injectiesensor (Niko Home Control, sommige P1-integraties)
    w_sens = [e for e in entiteiten if e["e"].startswith("sensor.") and e["u"] in ("W", "kW")]
    def _eerste(patroon):
        k = [e for e in w_sens if re.search(patroon, e["e"]) and not re.search(r"_l[123]\b|phase|fase|max|peak|piek|_\d+$", e["e"])]
        k.sort(key=lambda e: len(e["e"]))
        return k[0]["e"] if k else None
    uit["net_afname"] = _eerste(r"power_?from_?grid|vermogen_?van_?(het_)?net|afname_?vermogen|vermogen_?afname|power_?consumption_?grid|power_?import")
    uit["net_injectie"] = _eerste(r"power_?to_?grid|vermogen_?naar_?(het_)?net|injectie_?vermogen|vermogen_?injectie|power_?export|power_?production_?grid") if uit["net_afname"] else None
    # ---- Gasmeter (m³, totaal) – bv. HomeWizard P1
    gas = [e for e in entiteiten if e["e"].startswith("sensor.") and (e["u"] in ("m³", "m3") or e["c"] == "gas")]
    gas.sort(key=lambda e: (not re.search(r"total|totaal|gas_?meter|verbruik", e["e"]),
                            bool(re.search(r"today|vandaag|day|dag|hour|uur|flow|rate|per", e["e"])),
                            e["i"] != "homewizard", len(e["e"])))
    uit["gas"] = gas[0]["e"] if gas else None
    # ---- Toestellen met een vermogenssensor (slimme stekker, …)
    soorten = [("Wasmachine", r"wasmachine|washing_?machine|washer|lave_?linge|waschmaschine", 120, 1000),
               ("Droogkast", r"droogkast|droger|dryer|tumble|seche_?linge|trockner", 120, 900),
               ("Vaatwasser", r"vaatwas|afwasmachine|dishwasher|lave_?vaisselle|spuelmaschine|spülmaschine", 150, 800)]
    uit["toestellen"] = []
    for naam, patroon, duur, verm in soorten:
        kandidaten = [e for e in entiteiten if e["e"].startswith("sensor.") and e["u"] in ("W", "kW")
                      and (re.search(patroon, e["e"]) or re.search(patroon, (e["dn"] + " " + e["n"]).lower().replace(" ", "_")))]
        kandidaten.sort(key=lambda e: (bool(re.search(r"max|peak|piek|gemiddeld|average|standby|_l[123]\b", e["e"])),
                                       not re.search(r"power|vermogen", e["e"]), len(e["e"])))
        if kandidaten:
            uit["toestellen"].append({"naam": naam, "sensor": kandidaten[0]["e"],
                                      "standaard": {"duur_min": duur, "vermogen_w": verm}})
    uit["zon_vandaag"] = vandaag["e"] if vandaag else None
    uit["zon_morgen"] = morgen["e"] if morgen else None
    return uit


def _prefix_apparaat(entity_id):
    """Reserve zonder apparaatinfo: groepeer op de eerste twee woorden, bv. 'smart_1' of 'wallbox_power'."""
    obj = entity_id.split(".", 1)[1]
    delen = obj.split("_")
    return "pfx:" + "_".join(delen[:3] if len(delen) > 4 else delen[:2])


def lees(ha):
    """Alle entiteiten met apparaatinfo. Werkt in kleine stukken; valt terug op namen als HA weigert."""
    toestanden = [t for t in (ha.alle_toestanden() or []) if t["entity_id"].startswith(DOMEINEN)
                  and ".alfen_lokaal_" not in t["entity_id"]]
    info, fouten = {}, 0
    ids = [t["entity_id"] for t in toestanden]
    for i in range(0, len(ids), 120):
        stuk = ids[i:i + 120]
        try:
            tekst = ha.template(_apparaat_template(stuk))
        except Exception:  # noqa: BLE001
            fouten += 1
            continue
        for regel in tekst.split("|#|"):
            velden = regel.split(SCHEIDING)
            if len(velden) == 6:
                info[velden[0].strip()] = velden[1:]
    uit = []
    for t in toestanden:
        attr = t.get("attributes") or {}
        d, dn, m, md, integ = info.get(t["entity_id"], (None, "", "", "", ""))
        opties = attr.get("options")
        uit.append({
            "e": t["entity_id"], "n": str(attr.get("friendly_name") or t["entity_id"]), "s": str(t.get("state")),
            "u": str(attr.get("unit_of_measurement") or ""), "c": str(attr.get("device_class") or ""),
            "o": [str(o) for o in opties] if isinstance(opties, list) else [], "mx": attr.get("max"),
            "d": d or _prefix_apparaat(t["entity_id"]), "dn": dn or "", "m": m or "", "md": md or "", "i": integ or "",
        })
    if not uit:
        raise ValueError("geen entiteiten ontvangen van Home Assistant")
    if not info:  # geen apparaatinfo: slimmer groeperen op naam
        _hergroeperen(uit)
    return uit


SOC_ACHTERVOEGSEL = r"_(state_of_charge|soc|battery_level|batterij_?niveau|batterijniveau|battery_percent\w*|" \
                    r"charge_level|laadniveau|battery|batterij|accu)(_\d+)?$"


def _hergroeperen(uit):
    for e in uit:
        if re.search(LAADPAAL_WOORDEN, e["e"]):
            e["d"] = "pfx:laadpaal"
    for e in uit:
        if not (e["e"].startswith("sensor.") and e["u"] == "%"):
            continue
        obj = e["e"].split(".", 1)[1]
        if not re.search(SOC_ACHTERVOEGSEL, obj) or re.search(r"huawei|batterijen|batteries|luna|phone|iphone|pixel", obj):
            continue
        prefix = re.sub(SOC_ACHTERVOEGSEL, "", obj)
        if len(prefix) < 3:
            continue
        for x in uit:
            if x["e"].split(".", 1)[1].startswith(prefix + "_") and x["d"] != "pfx:laadpaal":
                x["d"] = "pfx:auto:" + prefix
