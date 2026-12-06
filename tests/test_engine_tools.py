import unittest
from datetime import date
from unittest.mock import patch

from evdschat.discovery import DiscoveredSeries
from evdschat.engine_tools import EngineTools


class EngineToolTests(unittest.TestCase):
    def test_stock_gdp_planning_enforces_total_gdp_and_the_requested_annual_basis(self):
        stock = DiscoveredSeries("TP.FDVY01", "Assets", "bie_fdvy", "AYLIK", "Türk lirası", {})
        gdp = DiscoveredSeries("TP.GDP", "Gayrisafi Yurt İçi Hasıla", "bie_gdp", "ÜÇ AYLIK", "bin TL", {})
        gva = DiscoveredSeries("TP.GVA", "Sektörler Toplamı", "bie_gdp", "YILLIK", "bin TL", {})
        sources = {source.code: source for source in (stock, gdp, gva)}
        engine = EngineTools(sources, request="Varlıklar / yearly GSYIH")
        payload = {
            "status": "proposal", "message": "", "name": "Assets / GDP",
            "formula": 'series("TP.FDVY01") / series("TP.GDP")', "unit": "ratio",
            "description": "Stock against yearly GDP.", "target_frequency": "quarterly",
            "inputs": [{"code": stock.code, "aggregation": "last"}, {"code": gdp.code, "aggregation": "none"}],
            "assumptions": ["Total nominal GDP.", "Compatible currency.", "Annual denominator."],
            "analysis_range": None, "needs_data_reason": None,
        }
        with self.assertRaisesRegex(ValueError, "yearly GDP"):
            engine.call("validate_plan", payload)
        annual = {
            **payload, "target_frequency": "annual",
            "inputs": [{"code": stock.code, "aggregation": "last"}, {"code": gdp.code, "aggregation": "sum"}],
        }
        self.assertTrue(engine.call("validate_plan", annual)["valid"])
        self.assertTrue(EngineTools(sources, request="Assets / quarterly GDP").call("validate_plan", payload)["valid"])
        with self.assertRaisesRegex(ValueError, "cannot substitute"):
            engine.call("validate_plan", {
                **annual, "formula": 'series("TP.FDVY01") / series("TP.GVA")',
                "inputs": [{"code": stock.code, "aggregation": "last"}, {"code": gva.code, "aggregation": "none"}],
            })
        total = (
            'series("TP.GDP") + lag(series("TP.GDP"),1) + '
            'lag(series("TP.GDP"),2) + lag(series("TP.GDP"),3)'
        )
        rolling = {**payload, "formula": f'series("TP.FDVY01") / ({total})'}
        self.assertTrue(engine.call("validate_plan", rolling)["valid"])
        window = {**payload, "formula": 'series("TP.FDVY01") / rolling_sum(series("TP.GDP"), 4)'}
        self.assertTrue(engine.call("validate_plan", window)["valid"])
        for denominator in (
            '4 * series("TP.GDP")', total.replace(" + ", " - "), 'rolling_sum(series("TP.GDP"), 3)',
            'rolling_mean(series("TP.GDP"), 4)',
        ):
            with self.subTest(denominator=denominator), self.assertRaisesRegex(ValueError, "yearly GDP"):
                engine.call("validate_plan", {**payload, "formula": f'series("TP.FDVY01") / ({denominator})'})

    def test_without_requested_frequency_the_finest_common_quarterly_target_is_required(self):
        stock = DiscoveredSeries("TP.FDVY01", "Assets", "bie_fdvy", "AYLIK", "milyon ABD doları", {})
        fx = DiscoveredSeries("TP.DK.USD.A.YTL", "(USD) ABD Doları (Döviz Alış)", "bie_dkdovytl", "GÜNLÜK", "Türk lirası", {})
        gdp = DiscoveredSeries("TP.GDP", "Gayrisafi Yurt İçi Hasıla", "bie_gdp", "ÜÇ AYLIK", "bin TL", {})
        sources = {source.code: source for source in (stock, fx, gdp)}
        engine = EngineTools(sources, request="Varlıklar / GSYIH, kur farkını dikkate al")
        total = " + ".join(
            ['series("TP.GDP")'] + [f'lag(series("TP.GDP"),{n})' for n in (1, 2, 3)]
        )
        quarterly = {
            "status": "proposal", "message": "", "name": "Assets / GDP",
            "formula": f'100 * series("TP.FDVY01") * series("TP.DK.USD.A.YTL") / ({total})', "unit": "%",
            "description": "Quarter-end assets in TRY over trailing four-quarter GDP.",
            "target_frequency": "quarterly",
            "inputs": [
                {"code": stock.code, "aggregation": "last"}, {"code": fx.code, "aggregation": "last"},
                {"code": gdp.code, "aggregation": "none"},
            ],
            "assumptions": ["Total nominal GDP.", "Quarter-end FX conversion.", "Rolling annual GDP."],
            "analysis_range": None, "needs_data_reason": None,
        }
        self.assertTrue(engine.call("validate_plan", quarterly)["valid"])
        annual = {
            **quarterly, "target_frequency": "annual",
            "formula": '100 * series("TP.FDVY01") * series("TP.DK.USD.A.YTL") / series("TP.GDP")',
            "inputs": [
                {"code": stock.code, "aggregation": "last"}, {"code": fx.code, "aggregation": "last"},
                {"code": gdp.code, "aggregation": "sum"},
            ],
        }
        with self.assertRaisesRegex(ValueError, "finest common target 'quarterly'"):
            engine.call("validate_plan", annual)
        explicit = EngineTools(sources, request="Yıllık Varlıklar / GSYIH, kur farkını dikkate al")
        self.assertTrue(explicit.call("validate_plan", annual)["valid"])
        yearly_gdp = DiscoveredSeries(
            "TP.GDP.Y", "Gayrisafi Yurt İçi Hasıla (Cari Fiyatlarla)", "bie_gdp", "YILLIK", "bin TL", {},
        )
        published_annual = {
            **annual, "formula": '100 * series("TP.FDVY01") * series("TP.DK.USD.A.YTL") / series("TP.GDP.Y")',
            "inputs": [
                {"code": stock.code, "aggregation": "last"}, {"code": fx.code, "aggregation": "last"},
                {"code": yearly_gdp.code, "aggregation": "none"},
            ],
        }
        with_both = EngineTools({**sources, yearly_gdp.code: yearly_gdp}, request="Varlıklar / GSYIH")
        with self.assertRaisesRegex(ValueError, "quarterly nominal GDP TP.GDP is verified"):
            with_both.call("validate_plan", published_annual)
        only_annual = EngineTools({stock.code: stock, fx.code: fx, yearly_gdp.code: yearly_gdp}, request="Varlıklar / GSYIH")
        self.assertTrue(only_annual.call("validate_plan", published_annual)["valid"])

    def test_extended_metadata_resolves_explicit_index_base_and_reuses_the_response(self):
        source = DiscoveredSeries("TP.CPI", "Genel", "bie_cpi", "AYLIK", "", {})
        engine = EngineTools({source.code: source}, start=date(2023, 1, 1), end=date(2025, 12, 31))
        metadata = {
            "SERIE.CODE": source.code, "DATAGROUP.CODE": source.datagroup,
            "SERIE.NAME": "Genel Endeks (2003=100)", "SERIE.NAME.ENG": "General Endeks (2003=100)",
            "FREQUENCY.STR": "AYLIK",
        }
        with patch("evdschat.discovery.fetch_series_metadata", return_value=metadata) as fetch:
            first = engine.call("get_series_metadata", {"codes": [source.code]})
            self.assertEqual(first[source.code]["source_unit"], "index")
            self.assertEqual(first[source.code]["evdspy_metadata"], metadata)
            engine.call("get_series_metadata", {"codes": [source.code]})
            with self.assertRaisesRegex(ValueError, "Unverified"):
                engine.call("get_series_metadata", {"codes": ["TP.INVENTED"]})
        fetch.assert_called_once()

    def test_metadata_does_not_guess_units_for_a_rate_or_monetary_series(self):
        source = DiscoveredSeries("TP.TEST", "Test", "bie_test", "AYLIK", "", {})
        for name in ("Genel Endeks yıllık değişim (2003=100)", "Assets in dollars", "Price index"):
            engine = EngineTools({source.code: source})
            metadata = {"SERIE.CODE": source.code, "DATAGROUP.CODE": source.datagroup, "SERIE.NAME": name}
            with self.subTest(name=name), patch("evdschat.discovery.fetch_series_metadata", return_value=metadata):
                self.assertEqual(engine.call("get_series_metadata", {"codes": [source.code]})[source.code]["source_unit"], "")

    def test_source_inspection_respects_annual_date_bounds_and_exposes_unknown_coverage(self):
        annual = DiscoveredSeries("TP.GDP", "Nominal GDP", "bie_gdp", "YILLIK", "bin TL", {
            "Başlangıç": "01-01-2024", "Bitiş": "01-01-2025",
        })
        unknown = DiscoveredSeries("TP.UNKNOWN", "GDP variant", "bie_gdp", "YILLIK", "bin TL", {})
        engine = EngineTools(
            {annual.code: annual, unknown.code: unknown}, start=date(2024, 1, 1), end=date(2025, 12, 31),
        )
        info = engine.call("inspect_sources", {"codes": [annual.code, unknown.code]})
        self.assertEqual(info[annual.code]["coverage"]["end"], "2025-12-31")
        self.assertTrue(info[annual.code]["coverage"]["overlaps_requested_range"])
        self.assertIsNone(info[unknown.code]["coverage"]["overlaps_requested_range"])
        self.assertTrue(info[unknown.code]["coverage"]["warnings"])
        self.assertEqual(info[annual.code]["canonical_unit"], "TRY")
        self.assertEqual(info[annual.code]["normalization_factor"], 1_000)

    def test_alignment_counts_are_complete_calendar_periods_not_observations(self):
        engine = EngineTools({}, start=date(2024, 1, 15), end=date(2025, 12, 15))
        self.assertEqual(engine.call("describe_alignment", {"frequency": "monthly"})["complete_calendar_periods"], 22)
        self.assertEqual(engine.call("describe_alignment", {"frequency": "annual"})["complete_calendar_periods"], 0)
        self.assertIsNone(engine.call("describe_alignment", {"frequency": "native"})["complete_calendar_periods"])

    def test_unused_nonoverlapping_sources_can_be_inspected_but_not_selected(self):
        source = DiscoveredSeries("TP.GDP", "GDP", "bie_gdp", "YILLIK", "bin TL", {
            "Başlangıç": "01-01-2026", "Bitiş": "01-01-2026",
        })
        engine = EngineTools({source.code: source}, start=date(2024, 1, 1), end=date(2025, 12, 31))
        self.assertFalse(engine.context()["verified_sources"][source.code]["coverage"]["overlaps_requested_range"])
        plan = {
            "status": "proposal", "message": "", "name": "GDP", "formula": 'series("TP.GDP")',
            "unit": "TRY", "description": "Annual nominal GDP.", "target_frequency": "annual",
            "inputs": [{"code": source.code, "aggregation": "none"}],
            "assumptions": ["Nominal GDP.", "Canonical lira.", "Annual flow."],
            "analysis_range": None, "needs_data_reason": None,
        }
        with patch("evdschat.evds.fetch_series") as fetch:
            with self.assertRaisesRegex(ValueError, "do not overlap"):
                engine.call("validate_plan", plan)
            for changes, reason in (
                ({"formula": '__import__("os")'}, "Use only"),
                ({"inputs": [{"code": "INVENTED", "aggregation": "none"}]}, "Unverified"),
            ):
                with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                    engine.call("validate_plan", {**plan, **changes})
            fetch.assert_not_called()
        selected = engine.build_indicator({
            **plan, "analysis_range": {"start": "2026-01-01", "end": "2026-12-31"},
        })
        self.assertEqual(selected.plan.analysis_start, "2026-01-01")
        self.assertEqual(selected.plan.analysis_end, "2026-12-31")

    def test_seasonal_policy_uses_published_sa_or_requires_local_demetrapy_and_blocks_double_adjustment(self):
        raw = DiscoveredSeries("TP.IP.RAW", "Sanayi Üretim Endeksi", "bie_ip", "AYLIK", "index", {})
        pub_sa = DiscoveredSeries(
            "TP.IP.SA", "Sanayi Üretim Endeksi (Mevsim ve Takvim Etkilerinden Arındırılmış)",
            "bie_ip", "AYLIK", "index", {},
        )
        sources = {raw.code: raw, pub_sa.code: pub_sa}
        base_plan = {
            "status": "proposal", "message": "", "name": "SA IP", "unit": "index",
            "description": "Seasonally adjusted industrial production.",
            "target_frequency": "monthly", "analysis_range": None, "needs_data_reason": None,
            "assumptions": ["Monthly index.", "Gap-free span.", "Seasonal adjustment applied."],
        }
        raw_only = {**base_plan, "formula": 'series("TP.IP.RAW")', "inputs": [{"code": raw.code, "aggregation": "none"}]}
        raw_sa = {**base_plan, "formula": 'sa(series("TP.IP.RAW"))', "inputs": [{"code": raw.code, "aggregation": "none"}]}
        pub_only = {**base_plan, "formula": 'series("TP.IP.SA")', "inputs": [{"code": pub_sa.code, "aggregation": "none"}]}
        pub_double = {**base_plan, "formula": 'sa(series("TP.IP.SA"))', "inputs": [{"code": pub_sa.code, "aggregation": "none"}]}

        with patch("evdschat.seasonal.unavailable_reason", return_value=None):
            # 1. General request ("seasonally adjusted" / "mevsimsellikten arındırılmış"):
            #    - Published SA from EVDS MCP is accepted directly
            #    - Unadjusted without sa() is rejected (must use demetrapy!)
            #    - Unadjusted wrapped in sa() is accepted
            #    - Double-adjusting published SA is rejected
            general = EngineTools(sources, request="Mevsimsellikten arındırılmış sanayi üretimi")
            self.assertTrue(general.seasonal_requested)
            self.assertFalse(general.local_seasonal_requested)
            self.assertTrue(general.call("validate_plan", pub_only)["valid"])
            self.assertTrue(general.call("validate_plan", raw_sa)["valid"])
            with self.assertRaisesRegex(ValueError, "demetrapy"):
                general.call("validate_plan", raw_only)
            with self.assertRaisesRegex(ValueError, "already published as seasonally adjusted"):
                general.call("validate_plan", pub_double)

            # 2. Explicit local tool request ("adjust it" / "demetrapy" / "TRAMO/SEATS" / "arındır"):
            #    - Must run sa()/trend() locally via demetrapy on unadjusted data
            for prompt in (
                "Get industrial production and adjust it",
                "Seasonally adjust industrial production with demetrapy",
                "Sanayi üretimini TRAMO/SEATS ile mevsimsellikten arındır",
            ):
                with self.subTest(prompt=prompt):
                    explicit = EngineTools(sources, request=prompt)
                    self.assertTrue(explicit.local_seasonal_requested)
                    with self.assertRaisesRegex(ValueError, "local seasonal adjustment with demetrapy"):
                        explicit.call("validate_plan", pub_only)
                    with self.assertRaisesRegex(ValueError, "local seasonal adjustment with demetrapy"):
                        explicit.call("validate_plan", raw_only)
                    self.assertTrue(explicit.call("validate_plan", raw_sa)["valid"])

