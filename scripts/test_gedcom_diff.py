#!/usr/bin/env python3
"""Testes do diagnóstico GEDCOM (scripts/gedcom_diff.py) — sem rede, sem I/O."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scripts import gedcom_diff as gd

SAMPLE = """0 HEAD
1 CHAR UTF-8
1 SOUR MyHeritage
0 @I1@ INDI
1 NAME João /Silva/
1 SEX M
1 BIRT
2 DATE 15 JAN 1864
2 PLAC Celorico da Beira
1 DEAT
2 DATE ABT 1930
1 FAMS @F1@
1 NOTE Nota de teste
0 @I2@ INDI
1 NAME Maria /Santos/
1 SEX F
1 BIRT
2 DATE 1866
1 FAMS @F1@
0 @I3@ INDI
1 NAME Manuel /Silva/
1 BIRT
2 DATE 1890
1 FAMC @F1@
0 @F1@ FAM
1 HUSB @I1@
1 WIFE @I2@
1 CHIL @I3@
1 MARR
2 DATE 1885
2 PLAC Celorico da Beira
0 TRLR
"""

DB = [
    {"id": 1, "nome": "João", "sobrenome": "Silva",
     "data_nascimento": "1864-01-15", "data_obito": "1931-02-01",
     "freguesia": "Celorico da Beira", "tipo_registo": "DEAT",
     "pai": "Manuel Silva", "mae": "Ana", "conjuge": "Maria Santos"},
    {"id": 2, "nome": "Maria", "sobrenome": "Santos",
     "data_nascimento": "1866-03-02", "data_obito": None,
     "freguesia": "Celorico da Beira", "tipo_registo": "BIRT"},
    {"id": 3, "nome": "Manuel", "sobrenome": "Silva",
     "data_nascimento": "1890-04-10", "data_obito": None,
     "freguesia": "Celorico da Beira", "tipo_registo": "BIRT"},
    {"id": 99, "nome": "José", "sobrenome": "Costa",
     "data_nascimento": "1700-01-01", "data_obito": "1710-01-01",
     "freguesia": "Trancoso", "tipo_registo": "DEAT"},
]


class TestParser(unittest.TestCase):
    def setUp(self):
        self.parsed = gd.parse_gedcom(SAMPLE)
        self.inds = {i["id"]: i for i in self.parsed["individuos"]}

    def test_counts(self):
        self.assertEqual(len(self.parsed["individuos"]), 3)
        self.assertEqual(len(self.parsed["familias"]), 1)

    def test_name_slash(self):
        self.assertEqual(self.inds["@I1@"]["nome"], "João Silva")
        self.assertEqual(self.inds["@I1@"]["given"], "João")
        self.assertEqual(self.inds["@I1@"]["surname"], "Silva")

    def test_family_links(self):
        joao = self.inds["@I1@"]
        self.assertEqual(joao["conjuges"], ["Maria Santos"])
        manuel = self.inds["@I3@"]
        self.assertEqual(manuel["pai"], "João Silva")
        self.assertEqual(manuel["mae"], "Maria Santos")
        self.assertEqual(joao["filhos"], ["Manuel Silva"])

    def test_event_date_and_note(self):
        joao = self.inds["@I1@"]
        self.assertEqual(joao["events"]["BIRT"][0]["date"], "15 JAN 1864")
        self.assertEqual(joao["events"]["BIRT"][0]["place"], "Celorico da Beira")
        self.assertIn("Nota de teste", joao["notas"])

    def test_meta(self):
        self.assertEqual(self.parsed["meta"]["charset"], "UTF-8")
        self.assertEqual(self.parsed["meta"]["source"], "MyHeritage")


class TestDates(unittest.TestCase):
    def test_full(self):
        d = gd.parse_gedcom_date("15 JAN 1864")
        self.assertEqual((d["year"], d["month"], d["day"]), (1864, 1, 15))
        self.assertEqual(gd._fmt_date(d), "1864-01-15")

    def test_abt(self):
        d = gd.parse_gedcom_date("ABT 1864")
        self.assertEqual(d["year"], 1864)
        self.assertEqual(d["qualifier"], "ABT")
        self.assertEqual(gd._fmt_date(d), "ABT 1864")

    def test_between(self):
        d = gd.parse_gedcom_date("BET 1850 AND 1860")
        self.assertEqual(d["qualifier"], "BET")
        self.assertEqual((d["year"], d["year2"]), (1850, 1860))

    def test_month_name_pt_style(self):
        d = gd.parse_gedcom_date("3 MAR 1900")
        self.assertEqual((d["year"], d["month"], d["day"]), (1900, 3, 3))

    def test_empty(self):
        self.assertIsNone(gd.parse_gedcom_date(""))
        self.assertIsNone(gd.parse_gedcom_date("sem data"))


class TestNames(unittest.TestCase):
    def test_particles_removed(self):
        self.assertEqual(gd.name_tokens("João da Silva"), ["joao", "silva"])

    def test_historical_variant(self):
        self.assertTrue(gd.token_eq("joao", "joam"))
        self.assertTrue(gd.token_eq("manuel", "manoel"))
        self.assertFalse(gd.token_eq("joao", "jose"))

    def test_soundex_does_not_equate_different_surnames(self):
        self.assertFalse(gd.token_eq("pichel", "paschoal"))
        self.assertFalse(gd.token_eq("maria", "mario"))
        self.assertFalse(gd.token_eq("antonia", "antonio"))
        self.assertFalse(gd.token_eq("francisco", "francisca"))
        self.assertFalse(gd.token_eq("luis", "luisa"))

    def test_real_orthographic_variants_still_match(self):
        self.assertTrue(gd.token_eq("silva", "sylva"))
        self.assertTrue(gd.token_eq("conceicao", "conceicam"))
        self.assertTrue(gd.token_eq("anna", "ana"))
        self.assertTrue(gd.token_eq("francisco", "francysco"))

    def test_overlap(self):
        self.assertEqual(gd.overlap_ratio(["joao", "silva"], ["joao", "silva"]), 1.0)
        self.assertEqual(gd.overlap_ratio(["joao", "silva"], ["jose", "costa"]), 0.0)


class TestScore(unittest.TestCase):
    def setUp(self):
        gd.parse_gedcom(SAMPLE)  # garante caches preenchidas
        self.inds = {i["id"]: i for i in gd.parse_gedcom(SAMPLE)["individuos"]}

    def test_exact_match_high(self):
        score, reasons = gd.score_match(self.inds["@I1@"], DB[0])
        self.assertGreaterEqual(score, 85)
        self.assertEqual(gd.bucket_for(score), gd.BUCKET_OK)
        self.assertIn("apelido igual", reasons)

    def test_different_person_low(self):
        score, _ = gd.score_match(self.inds["@I1@"], DB[3])
        self.assertLess(score, gd.SCORE_MAYBE)

    def test_date_conflict_penalised(self):
        rec = dict(DB[0], data_nascimento="1800-01-01", data_obito="1810-01-01")
        score_ok, _ = gd.score_match(self.inds["@I1@"], DB[0])
        score_bad, _ = gd.score_match(self.inds["@I1@"], rec)
        self.assertLess(score_bad, score_ok)

    def test_bucket_thresholds(self):
        self.assertEqual(gd.bucket_for(gd.SCORE_OK), gd.BUCKET_OK)
        self.assertEqual(gd.bucket_for(gd.SCORE_MAYBE), gd.BUCKET_MAYBE)
        self.assertEqual(gd.bucket_for(gd.SCORE_MAYBE - 1), gd.BUCKET_NONE)


class TestMatchAll(unittest.TestCase):
    def test_finds_best_records(self):
        inds = gd.parse_gedcom(SAMPLE)["individuos"]
        rows = {r["gedcom_id"]: r for r in gd.match_all(inds, DB)}
        self.assertEqual(rows["@I1@"]["db_id"], 1)
        self.assertEqual(rows["@I2@"]["db_id"], 2)
        self.assertEqual(rows["@I3@"]["db_id"], 3)
        self.assertEqual(rows["@I1@"]["balde"], gd.BUCKET_OK)

    def test_numeric_tokens_never_match(self):
        self.assertFalse(gd.token_eq("3", "74"))
        self.assertEqual(gd.name_tokens("José Luís 4 Martins"), ["jose", "luis", "martins"])

    def test_compound_given_with_empty_slash(self):
        given, surname = gd._ged_name_parts(
            {"given": "Maria dos Anjos", "surname": "", "nome": "Maria dos Anjos"})
        self.assertEqual(given, ["maria"])
        self.assertEqual(surname, ["anjos"])

    def test_partial_given_is_not_confirmed(self):
        ind = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME Maria José /Cabral/\n1 BIRT\n2 DATE 1900\n")["individuos"][0]
        rec = {"id": 1, "nome": "Jose Lourenco", "sobrenome": "Cabral",
               "data_nascimento": "1900-01-01", "data_obito": None,
               "freguesia": "Celorico da Beira", "tipo_registo": "BIRT"}
        e = gd.evaluate(ind, rec)
        self.assertNotEqual(e["bucket"], gd.BUCKET_OK)
        self.assertFalse(e["name_strong"])

    def test_junk_db_names_are_ignored(self):
        junk = {"id": 999, "nome": "Anonymo (No.", "sobrenome": "74)",
                "data_nascimento": "1861-08-08", "data_obito": None,
                "freguesia": "Celorico (Santa Maria)", "tipo_registo": "BIRT"}
        self.assertTrue(gd.is_junk_record(junk))
        ind = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME Francisco /Antonio/\n1 BIRT\n2 DATE 1861\n")["individuos"][0]
        rows = gd.match_all([ind], [junk, DB[0]])
        self.assertNotEqual(rows[0]["db_id"], 999)

    def test_same_db_record_kept_for_one_person_only(self):
        inds = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME João /Silva/\n1 BIRT\n2 DATE 1864\n"
            "0 @I2@ INDI\n1 NAME João /Silva/\n1 BIRT\n2 DATE 1864\n")["individuos"]
        rows = gd.match_all(inds, [DB[0]])
        self.assertEqual(sum(1 for r in rows if r["balde"] == gd.BUCKET_OK), 1)
        self.assertEqual(sum(1 for r in rows if "mesmo registo" in r["motivos"]), 1)

    def test_name_only_is_not_confirmed(self):
        ind = gd.parse_gedcom("0 @I1@ INDI\n1 NAME João /Silva/\n")["individuos"][0]
        rec = {"id": 1, "nome": "João", "sobrenome": "Silva",
               "data_nascimento": None, "data_obito": None,
               "freguesia": "", "tipo_registo": "DEAT"}
        e = gd.evaluate(ind, rec)
        self.assertEqual(e["bucket"], gd.BUCKET_MAYBE)
        self.assertFalse(e["corroborated"])

    def test_marriage_date_used_for_marr_records(self):
        inds = gd.parse_gedcom(SAMPLE)["individuos"]
        joao = next(i for i in inds if i["id"] == "@I1@")
        good = {"id": 1, "nome": "João", "sobrenome": "Silva",
                "data_nascimento": None, "data_obito": None,
                "data_casamento": "1885-05-01", "freguesia": "Celorico da Beira",
                "tipo_registo": "MARR"}
        self.assertEqual(gd.evaluate(joao, good)["bucket"], gd.BUCKET_OK)
        bad = dict(good, data_casamento="1900-05-01")
        self.assertNotEqual(gd.evaluate(joao, bad)["bucket"], gd.BUCKET_OK)

    def test_clean_note_strips_html(self):
        self.assertEqual(
            gd.clean_note('<p>Falceu &agrave;s 08:00h</p><p>registo</p>'),
            "Falceu às 08:00h registo",
        )
        self.assertEqual(gd.clean_note("<p>texto visível</p>/p>"), "texto visível")
        self.assertEqual(gd.clean_note("font-family: Arial; color: red;"), "")

    def test_extras_detects_missing_info(self):
        inds = {i["id"]: i for i in gd.parse_gedcom(SAMPLE)["individuos"]}
        rec = dict(DB[0], data_nascimento=None, data_obito=None)
        extras = gd.extras_for(inds["@I1@"], rec)
        self.assertTrue(any("nascimento" in e for e in extras))
        self.assertTrue(any("óbito" in e for e in extras))

    def test_abt_date_not_flagged_as_conflict(self):
        inds = {i["id"]: i for i in gd.parse_gedcom(SAMPLE)["individuos"]}
        # GEDCOM diz "ABT 1930"; BD diz 1931 -> tolerado.
        extras = gd.extras_for(inds["@I1@"], DB[0])
        self.assertFalse(any("óbito divergente" in e for e in extras))

    def test_no_candidates_no_crash(self):
        inds = gd.parse_gedcom("0 @I1@ INDI\n1 NAME Zulmira /Xavier/\n")["individuos"]
        rows = gd.match_all(inds, DB)
        self.assertEqual(rows[0]["balde"], gd.BUCKET_NONE)

    def test_single_name_without_data_is_insufficient(self):
        inds = gd.parse_gedcom("0 @I1@ INDI\n1 NAME Maria //\n")["individuos"]
        rows = gd.match_all(inds, DB)
        self.assertEqual(rows[0]["balde"], gd.BUCKET_NONE)
        self.assertIn("insuficientes", rows[0]["motivos"])


class TestPrivacy(unittest.TestCase):
    def ind(self, body):
        return gd.parse_gedcom("0 HEAD\n1 CHAR UTF-8\n" + body + "0 TRLR\n")["individuos"][0]

    def test_dead_person_is_not_living(self):
        ind = self.ind("0 @I1@ INDI\n1 NAME João /Silva/\n1 BIRT\n2 DATE 1864\n1 DEAT\n2 DATE 1930\n")
        self.assertFalse(gd.is_living_person(ind, current_year=2026))

    def test_person_born_long_ago_is_not_living(self):
        ind = self.ind("0 @I1@ INDI\n1 NAME João /Silva/\n1 BIRT\n2 DATE 1900\n")
        self.assertFalse(gd.is_living_person(ind, current_year=2026))

    def test_recent_or_unknown_is_living(self):
        recent = self.ind("0 @I1@ INDI\n1 NAME João /Silva/\n1 BIRT\n2 DATE 2001\n")
        unknown = self.ind("0 @I1@ INDI\n1 NAME Maria //\n")
        self.assertTrue(gd.is_living_person(recent, current_year=2026))
        self.assertTrue(gd.is_living_person(unknown, current_year=2026))

    def test_child_born_long_ago_makes_parent_dead(self):
        parsed = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME Pai //\n1 FAMS @F1@\n"
            "0 @I2@ INDI\n1 NAME Filho //\n1 BIRT\n2 DATE 1900\n1 FAMC @F1@\n"
            "0 @F1@ FAM\n1 HUSB @I1@\n1 CHIL @I2@\n"
        )
        by_id = {p["id"]: p for p in parsed["individuos"]}
        self.assertFalse(gd.is_living_person(by_id["@I1@"], by_id, current_year=2026))

    def test_public_rows_masks_living(self):
        inds = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME Vivo /Silva/\n1 BIRT\n2 DATE 2000\n"
            "0 @I2@ INDI\n1 NAME Morto /Silva/\n1 BIRT\n2 DATE 1850\n1 DEAT\n2 DATE 1900\n"
        )["individuos"]
        rows = gd.match_all(inds, DB)
        public = {r["gedcom_id"]: r for r in gd.public_rows(rows, inds)}
        vivo = public["@I1@"]
        self.assertEqual(vivo["nome"], "Privado")
        self.assertTrue(vivo["vivo"])
        self.assertEqual(vivo["nascimento"], "")
        self.assertEqual(vivo["db_nome"], "")
        self.assertFalse(public["@I2@"]["vivo"])


class TestPlans(unittest.TestCase):
    def setUp(self):
        self.inds = gd.parse_gedcom(SAMPLE)["individuos"]
        self.rows = gd.match_all(self.inds, DB)

    def test_tree_improvements_suggest_missing_parent(self):
        # João já tem mulher, mas o registo DB[0] dá pai e mãe que o GEDCOM não tem.
        improvements = gd.build_tree_improvements(self.rows, self.inds)
        joao = [i for i in improvements if i["gedcom_id"] == "@I1@" and i["campo"] == "pai"]
        self.assertTrue(joao)
        self.assertEqual(joao[0]["valor_sugerido"], "Manuel Silva")

    def test_clean_name_removes_disambiguators(self):
        self.assertEqual(gd._clean_name("Manuel 58 Lucas"), "Manuel Lucas")
        self.assertEqual(gd._clean_name("Caterina? Ferreira 923"), "Caterina? Ferreira")

    def test_tree_improvements_never_suggest_same_value(self):
        improvements = gd.build_tree_improvements(self.rows, self.inds)
        for i in improvements:
            if i["tipo"] == "acrescentar":
                self.assertNotEqual(gd._norm(i["valor_atual"]), gd._norm(i["valor_sugerido"]))

    def _row(self, **over):
        row = {
            "gedcom_id": "@I1@", "nome": "João Silva", "balde": gd.BUCKET_OK,
            "db_id": 1, "db_nome": "João Silva", "db_tipo": "DEAT",
            "db_freguesia": "Celorico da Beira", "db_nasc": "", "db_obito": "",
            "db_casamento": "", "db_profissao": "", "db_pai": "", "db_mae": "",
        }
        row.update(over)
        return row

    def test_db_suggestions_exclude_living(self):
        ind = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME João /Silva/\n1 BIRT\n2 DATE 15 JAN 2000\n")["individuos"][0]
        row = self._row(db_nasc="2000-01-15", db_tipo="BIRT")
        self.assertEqual(gd.build_db_suggestions([row], [ind]), [])

    def test_db_suggestions_fill_missing_birth_of_deceased(self):
        ind = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME João /Silva/\n1 BIRT\n2 DATE 15 JAN 1880\n")["individuos"][0]
        row = self._row()
        suggestions = gd.build_db_suggestions([row], [ind])
        self.assertTrue(any(s["campo"] == "data_nascimento" and s["tipo"] == "preencher"
                            for s in suggestions))

    def test_db_suggestions_only_fill_empty_fields(self):
        ind = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME João /Silva/\n1 BIRT\n2 DATE 15 JAN 1880\n")["individuos"][0]
        row = self._row(db_nasc="1800-01-01")
        suggestions = gd.build_db_suggestions([row], [ind])
        for s in suggestions:
            if s["tipo"] == "preencher":
                self.assertEqual(s["valor_atual"], "")
        birth = [s for s in suggestions if s["campo"] == "data_nascimento"]
        self.assertEqual(birth[0]["tipo"], "conflito")
        self.assertEqual(birth[0]["valor_atual"], "1800-01-01")

    def test_relative_candidates_find_siblings(self):
        records = DB + [
            {"id": 10, "nome": "Ana", "sobrenome": "Silva",
             "data_nascimento": "1868-01-01", "data_obito": None,
             "freguesia": "Celorico da Beira", "tipo_registo": "BIRT",
             "pai": "Manuel Silva", "mae": "Ana", "conjuge": "",
             "profissao": "", "naturalidade": ""},
        ]
        relatives = gd.build_relative_candidates(self.rows, self.inds, records)
        self.assertTrue(any(r["relacao"] == "irmão/irmã" and r["candidato_id"] == 10
                            for r in relatives))

    def test_junk_relative_names_rejected(self):
        for name in ("Viuva a 28-09-1745", "Pobre mendigo",
                     "Egreja Catholica Apostolica Romana", "Exposto de Coimbra"):
            self.assertTrue(gd._is_junk_text(name), name)
        for name in ("Maria de Jesus", "Antonio da Fonseca", "José Alexandre"):
            self.assertFalse(gd._is_junk_text(name), name)

    def test_same_name_loose(self):
        self.assertTrue(gd._same_name_loose("Leonor de Jesus", "Leonor de Jezus"))
        self.assertTrue(gd._same_name_loose("José Silva", "Jose Silva"))
        self.assertFalse(gd._same_name_loose("Maria Silva", "Maria Sousa"))
        self.assertFalse(gd._same_name_loose("Ana Silva", "Ana"))

    def _links(self, inds, rows):
        relatives = gd.build_relative_candidates(rows, inds, [])
        return gd.build_tree_links(rows, inds, relatives)

    def test_tree_links_parent_already_in_tree(self):
        inds = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME João /Silva/\n1 SEX M\n"
            "0 @I2@ INDI\n1 NAME Manuel /Costa/\n1 SEX M\n"
        )["individuos"]
        rows = [self._row(db_id=5, gedcom_id="@I1@", db_pai="Manuel Costa")]
        links = self._links(inds, rows)
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["relacao"], "filiação")
        self.assertEqual(links[0]["pessoa_b_nome"], "Manuel Costa")

    def test_ambiguous_relative_is_not_linked(self):
        inds = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME João /Silva/\n1 SEX M\n"
            "0 @I2@ INDI\n1 NAME Manuel /Costa/\n1 SEX M\n"
            "0 @I3@ INDI\n1 NAME Manuel /Costa/\n1 SEX M\n"
        )["individuos"]
        rows = [self._row(db_id=5, gedcom_id="@I1@", db_pai="Manuel Costa")]
        ambiguous: list = []
        relatives = gd.build_relative_candidates(rows, inds, [])
        links = gd.build_tree_links(rows, inds, relatives, ambiguous)
        self.assertEqual(links, [])
        self.assertEqual(len(ambiguous), 1)
        self.assertIn("Manuel Costa", ambiguous[0]["opcoes"])

    def test_checklist_skips_flagged_links(self):
        import tempfile
        links = [
            {"relacao": "filiação", "acao": "ligar A a B", "evidencia": "registo 1",
             "pessoa_a_id": "@I1@", "pessoa_a_nome": "A", "pessoa_b_nome": "B",
             "registo_id": 1, "confianca": "confirmado", "verificar": "", "notas": ""},
            {"relacao": "filiação", "acao": "ligar C a D", "evidencia": "registo 2",
             "pessoa_a_id": "@I3@", "pessoa_a_nome": "C", "pessoa_b_nome": "D",
             "registo_id": 2, "confianca": "confirmado",
             "verificar": "datas pouco plausíveis", "notas": ""},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "lote.md"
            n = gd.write_links_checklist(links, path)
            self.assertEqual(n, 1)
            text = path.read_text(encoding="utf-8")
            self.assertIn("ligar A a B", text)
            self.assertNotIn("ligar C a D", text)

    def test_duplicate_pairs_need_evidence(self):
        inds = gd.parse_gedcom(
            "0 @I1@ INDI\n1 NAME Maria /Silva/\n1 BIRT\n2 DATE 1880\n"
            "0 @I2@ INDI\n1 NAME Maria /Silva/\n1 BIRT\n2 DATE 1881\n"
            "0 @I3@ INDI\n1 NAME Maria /Silva/\n1 BIRT\n2 DATE 1850\n"
            "0 @I4@ INDI\n1 NAME Maria /Costa/\n1 BIRT\n2 DATE 1850\n"
        )["individuos"]
        pairs = gd.build_duplicate_pairs(inds)
        self.assertEqual(len(pairs), 1)
        self.assertEqual({pairs[0]["pessoa_a_id"], pairs[0]["pessoa_b_id"]},
                         {"@I1@", "@I2@"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
