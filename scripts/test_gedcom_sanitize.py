#!/usr/bin/env python3
"""Testes do sanitizador de GEDCOM — sem rede, sem ficheiros reais."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts import gedcom_diff as gd
from scripts.gedcom_sanitize import sanitize_gedcom

SAMPLE = """0 HEAD
1 CHAR UTF-8
1 SOUR MyHeritage
1 FILE Exported by MyHeritage from Conta Privada
1 _EXPORTED_FROM_SITE_ID 123456
0 @I1@ INDI
1 NAME João /Silva/
1 EMAIL joao@example.com
1 PHON 912345678
1 BIRT
2 DATE 1864
1 OBJE
2 FORM jpg
2 FILE https://example.com/foto.jpg
1 RESI
2 ADDR
3 ADR1 São Pedro
3 CITY Celorico da Beira
1 NOTE Nota visível
0 @I2@ INDI
1 NAME Maria /Santos/
1 BIRT
2 DATE 1866
0 TRLR
"""


class TestSanitize(unittest.TestCase):
    def test_removes_contacts_and_photos(self):
        clean, counts = sanitize_gedcom(SAMPLE)
        self.assertNotIn("EMAIL", clean)
        self.assertNotIn("PHON", clean)
        self.assertNotIn("OBJE", clean)
        self.assertNotIn("example.com", clean)
        self.assertEqual(counts["email"], 1)
        self.assertEqual(counts["phon"], 1)
        self.assertEqual(counts["obje"], 1)

    def test_removes_export_identifiers(self):
        clean, counts = sanitize_gedcom(SAMPLE)
        self.assertNotIn("Conta Privada", clean)
        self.assertNotIn("_EXPORTED_FROM_SITE_ID", clean)
        self.assertNotIn("1 FILE", clean)
        self.assertEqual(counts["cabecalho"], 2)

    def test_keeps_names_dates_and_places(self):
        clean, _ = sanitize_gedcom(SAMPLE)
        self.assertIn("João /Silva/", clean)
        self.assertIn("2 DATE 1864", clean)
        self.assertIn("2 DATE 1866", clean)
        self.assertIn("São Pedro", clean)
        self.assertIn("Nota visível", clean)

    def test_output_is_still_valid_gedcom(self):
        clean, _ = sanitize_gedcom(SAMPLE)
        parsed = gd.parse_gedcom(clean.encode("utf-8"))
        self.assertEqual(len(parsed["individuos"]), 2)
        self.assertEqual(parsed["individuos"][0]["nome"], "João Silva")

    def test_keeps_photos_when_asked(self):
        clean, counts = sanitize_gedcom(SAMPLE, remove_photos=False)
        self.assertIn("OBJE", clean)
        self.assertEqual(counts["obje"], 0)

    def test_removes_addresses_only_when_asked(self):
        clean, _ = sanitize_gedcom(SAMPLE)
        self.assertIn("São Pedro", clean)
        clean, counts = sanitize_gedcom(SAMPLE, remove_addresses=True)
        self.assertNotIn("São Pedro", clean)
        self.assertEqual(counts["addr"], 1)

    def test_does_not_swallow_next_person(self):
        clean, _ = sanitize_gedcom(SAMPLE)
        self.assertIn("0 @I2@ INDI", clean)
        self.assertIn("Maria /Santos/", clean)


if __name__ == "__main__":
    unittest.main(verbosity=2)
