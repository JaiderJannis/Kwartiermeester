"""Piekuitleg (capaciteit/piek.py). Draaien: python3 -m unittest tests/test_piek.py"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "capaciteit"))
import capaciteit as c  # noqa: E402
import piek  # noqa: E402

Q = c.kwartier_start(time.mktime((2026, 11, 10, 18, 0, 0, 0, 0, -1)))


def rij(**k):
    return {"ts": Q, "w": 6000, "doel": 4000, "vorig": 0, "lp": 0, "i": 0, "bl": 0, "bo": 0, "z": 0, "blok": 0, "s1": 50,
            "min_soc": 10, "cap": 10, "ontl_max": 5000, "lp_min": 1400, "toestellen": [], **k}


class Uitleg(unittest.TestCase):
    def test_auto_trager(self):
        u = piek.uitleg(rij(lp=3700, bo=3000), 60)
        self.assertIn("De auto trager laden (hoogstens 1.700 W in plaats van 3.700 W) was genoeg om onder 4.000 W", u["advies"])
        self.assertEqual(u["kost_eur"], 10.0)

    def test_auto_pauzeren(self):
        self.assertIn("auto even pauzeren was genoeg", piek.uitleg(rij(lp=2500))["advies"])

    def test_batterij_leeg(self):
        u = piek.uitleg(rij(s1=8))
        self.assertIn("leeg (8 %)", u["batterij"])
        self.assertIn("0,5 kWh meer in de batterij overhouden (5 %)", u["advies"])

    def test_batterij_tegengehouden(self):
        self.assertIn("batterij laten bijspringen", piek.uitleg(rij(blok=1, blok_reden="sparen voor de dure uren"))["advies"])
        u = piek.uitleg(rij(lp=3700, blok=1, blok_reden="auto laadt van het net"))
        self.assertNotIn("bijspringen", u["advies"] + u["ook"])

    def test_alleen_samen(self):
        u = piek.uitleg(rij(w=7000, lp=1600, bo=4500, toestellen=[{"naam": "Airco living", "w": 1500, "soort": "airco", "geschat": True}]))
        self.assertIn("Alleen samen", u["advies"])
        self.assertNotIn("airco Airco", u["advies"])

    def test_huis_zonder_meter(self):
        self.assertIn("zonder eigen meter", piek.uitleg(rij(bo=4500))["advies"])

    def test_som_klopt_en_schatting_begrensd(self):
        u = piek.uitleg(rij(w=3000, doel=2500, lp=1000, z=500, toestellen=[{"naam": "Airco", "w": 5000, "soort": "airco", "geschat": True},
                                                                         {"naam": "Was", "w": 1500, "soort": "taak", "geschat": False}]))
        self.assertAlmostEqual(sum(x["w"] for x in u["verbruik"]), 3500, delta=3)

    def test_onder_doel_en_zonder_details(self):
        self.assertIn("onder je doel", piek.uitleg(rij(w=3000))["advies"])
        self.assertIn("niet bewaard", piek.uitleg({"ts": Q, "w": 6000, "doel": 4000, "details": "geen"})["noot"])

    def test_al_hogere_piek(self):
        self.assertIn("5.500 W (de piek die er deze maand al stond)", piek.uitleg(rij(vorig=5500, lp=3000))["advies"])


class Regeling(unittest.TestCase):
    def setUp(self):
        self.map = tempfile.TemporaryDirectory()
        p = lambda n: os.path.join(self.map.name, n)  # noqa: E731
        self.p = p
        self.nu = Q
        for doel in ("capaciteit.time.time", "piek.time.time"):
            m = mock.patch(doel, lambda: self.nu)
            m.start()
            self.addCleanup(m.stop)
        self.addCleanup(self.map.cleanup)
        self.r = self.maak()

    def maak(self):
        r = c.Regelaar(dict(c.DEFAULT_CONFIG), c.JsonBestand(self.p("s.json"), c.DEFAULT_SETTINGS), c.JsonBestand(self.p("st.json"), {}),
                       c.Database(self.p("db")), c.HomeAssistant("", ""), mock.Mock())
        r.settings.update(doel_w=4000, meetpunten=[{"id": "a", "naam": "Living", "sensor": "", "aan_entiteit": "climate.x", "schatting_w": 800}])
        r.meld = []
        r._melden = lambda titel, tekst: r.meld.append(tekst)
        return r

    def draai(self, tot, net, batt=0, lp=0, airco=0, soc=50):
        while self.nu < tot:
            r = self.r
            r.laatst_ok, r.net_w, r.batt_w, r.lp_w, r.soc, r.pv_w = self.nu, net, batt, lp, soc, 0.0
            r.meet_w, r.meet_geschat = {"a": airco}, {"a"}
            r._integreren(self.nu)
            self.nu += 5

    def test_hele_kwartier(self):
        self.draai(Q + 900, 1000)
        self.draai(Q + 1350, 8000, batt=-1000, lp=3700, airco=800)
        self.r._bewaar_state()                          # herstart midden in het kwartier
        self.r = self.maak()
        self.draai(Q + 1805, 4000, batt=-1000, lp=3700, airco=800, soc=40)
        d = self.r.db.piek(Q + 900)
        self.assertAlmostEqual(d["w"], 6000, delta=80)
        self.assertAlmostEqual(d["lp"], 3700, delta=40)
        self.assertAlmostEqual(d["bo"], 1000, delta=20)
        self.assertEqual(d["toestellen"][0]["soort"], "airco")
        self.assertEqual(len(self.r.meld), 1)
        self.assertIn("Toen draaide: auto 3.7", self.r.meld[0])
        g = [x for x in self.r.gebeurtenissen if x["tekst"].startswith("Piekuitleg")]
        self.assertEqual(g[0]["soort"], "piek")
        o = self.r.piek_overzicht()
        self.assertEqual(o["maanden"][0]["pieken"][0]["ts"], Q + 900)
        self.assertEqual(len(o["maanden"][0]["pieken"]), 1)  # het eerste kwartier bleef onder het doel
        self.assertTrue(self.r.piek_status({"ts": Q + 900, "piek_w": 6000})["advies"])

    def test_oude_piek_uit_kwartierdetail(self):
        self.r.db.kwartier_opslaan(Q, 6500)
        self.r.db.detail_opslaan(Q, {"a": 1.6, "i": 0, "lp": 0.9, "bl": 0, "bo": 0.1, "z": 0, "s0": 20, "s1": 12})
        self.nu += 900
        u = self.r.piek_overzicht()["maanden"][0]["pieken"][0]
        self.assertEqual(u["details"], "deels")
        self.assertIn("auto even pauzeren", u["advies"])

    def test_fout_stopt_kwartier_niet(self):
        self.r.db.piek_opslaan = mock.Mock(side_effect=OSError("vol"))
        self.draai(Q + 905, 6000)
        self.assertEqual(len(self.r.meld), 1)
        self.assertEqual(len(self.r.db.kwartieren(0)), 1)

    def test_backup(self):
        self.r.db.piek_opslaan(Q, {"w": 1})
        g = self.r.db.alles()
        self.r.db.conn.execute("DELETE FROM piek")
        self.r.db.alles_terugzetten(g)
        self.assertEqual(self.r.db.piek(Q), {"w": 1})


if __name__ == "__main__":
    unittest.main()
