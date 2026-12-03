import numpy as np
import pandas as pd
import pytest

from climacred.config import cnae_to_sector, sector_id
from climacred.engine import Params, asrf_k, run, stress_pd
from climacred.io import load_dpd, load_portfolio


def test_dz_equals_add_at_reference_pd():
    ps_add = stress_pd([0.0262], [25.77], [0.0262], "add")
    ps_dz = stress_pd([0.0262], [25.77], [0.0262], "dz")
    assert ps_add[0] == pytest.approx(0.2839, abs=1e-9)
    assert ps_dz[0] == pytest.approx(0.2839, abs=1e-9)


def test_dz_preserves_order_and_is_milder_for_good_ratings():
    ps = stress_pd([0.0015, 0.005, 0.08], [25.77] * 3, [0.0262] * 3, "dz")
    assert ps[0] == pytest.approx(0.054888, abs=1e-5)
    assert np.all(np.diff(ps) > 0)


def test_missing_dpd_keeps_base_pd():
    assert stress_pd([0.01], [np.nan], [0.02], "dz")[0] == 0.01


def test_asrf_known_value():
    # PD 1%, LGD 45%, M 2,5 -> RW ≈ 92,32% (tabela ilustrativa do BCBS), K = RW/12,5
    assert asrf_k(0.01, 0.45, 2.5) == pytest.approx(0.9232 / 12.5, abs=5e-5)


def test_mapping():
    assert cnae_to_sector("01") == "Agriculture" and cnae_to_sector("35") == "Power Supply"
    assert cnae_to_sector("47") == "Market Services" and cnae_to_sector("1931-1/00") == "Biofuels"
    assert cnae_to_sector("2441") == "Non-ferrous metals" and cnae_to_sector("24") == "Ferrous metals"
    assert sector_id("pd_adjustment|Non-ferrous metals".split("|")[-1]) == "Non-ferrous metals"
    assert sector_id("coal fired") == "Coal fired" and sector_id("agri") == "Agriculture"


def test_example_run_illustrative():
    cart, bad = load_portfolio()
    data = load_dpd()
    out = run(cart, data, Params(ref="cart"))
    assert len(cart) == 160 and not bad
    w = max(out["results"], key=lambda r: r["ev"]["dtot"])
    assert w["sc"]["id"] == "DAPS_SAM" and w["ref_used"] == "cart"
    # sem baseline_pd na série ilustrativa, o modo 'ngfs' recai na média da carteira
    out2 = run(cart, data, Params(ref="ngfs"))
    assert out2["results"][0]["ref_used"] == "cart"


def test_climacred_format_with_baseline():
    import tempfile
    from pathlib import Path
    _td = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # sem tmp_path: evita a limpeza da .pytest_tmp no Windows
    f = Path(_td.name) / "CLIMACRED_teste.csv"
    f.write_text("Model,Scenario,Region,Variable,Unit,2022,2023,2024,2025,2026,2027,2028,2029,2030\n"
                 "CLIMACRED,DAPS_SAM,Brazil - BRA,pd_adjustment|Agriculture,abs. change,0,0,0,0,26.641,6.66,1.665,0.416,0.104\n"
                 "CLIMACRED,DAPS_SAM,Brazil - BRA,baseline_pd|Agriculture,value/level,32.7,40.2,45.373,43.379,41.44,39.701,38.178,36.635,35.191\n",
                 encoding="utf-8")
    data = load_dpd(f)
    assert [s["id"] for s in data["scenarios"]] == ["DAPS_SAM"]
    assert set(data["dpd"].pais) == {"Brasil"} and set(data["base"].pais) == {"Brasil"}
    cart = pd.DataFrame({"id_contrato": ["A", "B"], "cliente": ["x", "y"], "cnae": ["01", "01"], "setor_ngfs": ["", ""],
                         "pais": ["Brasil"] * 2, "uf": ["MT"] * 2, "rating": ["A", "B"], "pd_12m": [0.0262, 0.0015],
                         "lgd": [0.45] * 2, "ead": [100.0] * 2, "prazo_anos": [2.5] * 2, "provisao": [0.0] * 2})
    out = run(cart, data, Params(ref="ngfs", year=2026))
    per = out["results"][0]["per"].set_index("id_contrato")
    # Δz = Φ⁻¹(41,44% + 26,641%) − Φ⁻¹(41,44%) ≈ 0,686 -> PD 2,62% vai a ≈ 10,5%
    assert per.loc["A", "pd_estressada"] == pytest.approx(0.105, abs=2e-3)
    assert out["results"][0]["ref_used"] == "ngfs"


def test_article_pdf():
    from climacred.article import build_article
    cart, _ = load_portfolio()
    data = load_dpd()
    from climacred.creditrisk import CRParams, run_crplus
    out = run(cart, data, Params())
    out["crp"] = run_crplus(out, CRParams())
    pdf = build_article(out, data, "ex", "Autor Teste")
    assert pdf[:4] == b"%PDF" and len(pdf) > 50_000


def test_creditrisk_fft_matches_panjer():
    from climacred.creditrisk import CRParams, _panjer_nb, crplus
    rng = np.random.default_rng(1)
    pdv, E = rng.uniform(0.005, 0.05, 40), rng.uniform(1, 20, 40)
    cp = CRParams(sectors="single", vol_ratio=0.8, bands_max=20)
    L0 = E.max() / 20
    r = crplus(pdv, E, np.array(["a"] * 40), cp, L0)
    nu = np.maximum(1, np.rint(E / L0)).astype(int)
    mu, sig = pdv.sum(), 0.8 * pdv.sum()
    f = np.pad(np.bincount(nu, weights=pdv) / mu, (0, r["n"]))[: r["n"]]
    beta = sig ** 2 / mu
    g = _panjer_nb(f, (mu / sig) ** 2, beta / (1 + beta), r["n"])
    assert np.abs(g - r["dist"]).max() < 1e-12
    assert r["cea"] == pytest.approx(r["pe"] + r["pi"])


def test_creditrisk_stress_increases_cea():
    from climacred.creditrisk import CRParams, run_crplus
    cart, _ = load_portfolio()
    data = load_dpd()
    out = run(cart, data, Params())
    crp = run_crplus(out, CRParams())
    assert all(v["cea"] >= crp["base"]["cea"] - 1e-9 for v in crp["cen"].values())


def test_capital_compare_and_model_choice():
    from climacred.creditrisk import CRParams, run_crplus
    from climacred.report import capital_compare, model_delta, worst_model
    cart, _ = load_portfolio()
    data = load_dpd()
    out = run(cart, data, Params(irb_scale=1.06))
    out["crp"] = run_crplus(out, CRParams())
    cc = capital_compare(out)
    assert {"CEA ASRF (PE + K·EAD)", "CEA CreditRisk+"} <= set(cc.columns)
    base = out["base"]
    assert cc.iloc[0]["CEA ASRF (PE + K·EAD)"] == pytest.approx(base["pe"] + base["cap"])
    out["cap_model"] = "crp"
    w = worst_model(out)
    assert model_delta(out, w)["dtot"] == pytest.approx(out["crp"]["cen"][w["sc"]["id"]]["cea"] - out["crp"]["base"]["cea"])


def test_equation_assets_present():
    import json
    import os
    d = os.path.join(os.path.dirname(__file__), "..", "climacred", "assets", "eq")
    man = json.load(open(os.path.join(d, "manifest.json"), encoding="utf-8"))
    assert len(man) >= 12 and all(os.path.exists(os.path.join(d, f"{k}.png")) for k in man)


def test_horizon_adjustment_shrinks_dz():
    from climacred.engine import annualize, stress_pd
    assert annualize(0.41, 1) == pytest.approx(0.41)
    assert annualize(1 - 0.9 ** 5, 5) == pytest.approx(0.1)
    p1 = stress_pd([0.01], [2.6], [0.41], "dz", horizon=1)[0]
    p5 = stress_pd([0.01], [2.6], [0.41], "dz", horizon=5)[0]
    assert 0.01 < p5 < p1


def test_stage3_not_shocked_and_consistent():
    from climacred.creditrisk import CRParams, run_crplus
    cart, _ = load_portfolio()
    out = run(cart, load_dpd(), Params())
    c = out["portfolio"]
    dm = c["default"].to_numpy(bool)
    assert dm.sum() == 3
    tot = (c.lgd * c.ead)[dm].sum()
    assert (c.peb + c.capb)[dm].sum() == pytest.approx(tot)
    for r in out["results"]:
        per = r["per"]
        assert (per.loc[dm, "delta_pe"].abs().max(), per.loc[dm, "delta_capital"].abs().max()) == (0, 0)
    crp = run_crplus(out, CRParams())
    assert crp["perda_def"] == pytest.approx(tot)


def test_benefits_decomposition_and_toggle():
    from climacred.creditrisk import CRParams, run_crplus
    from climacred.report import model_delta
    cart, _ = load_portfolio()
    data = load_dpd()
    on = run(cart, data, Params(year=2030))
    off = run(cart, data, Params(year=2030, benefits=False))
    on["crp"], off["crp"] = run_crplus(on, CRParams()), run_crplus(off, CRParams())
    for a, b in zip(on["results"], off["results"]):
        for m in ("asrf", "crp"):
            da, db = model_delta(on, a, m), model_delta(off, b, m)
            assert da["acr"] + da["ben"] == pytest.approx(da["dtot"])
            assert da["ben"] <= 1e-9 and db["ben"] == pytest.approx(0, abs=1e-6)
            assert db["dtot"] == pytest.approx(da["acr"], rel=1e-6, abs=1e-6)
        assert (b["per"]["pd_estressada"] >= b["per"]["pd_base"] - 1e-12).all()


def test_shocked_base_export():
    import io as _io
    from climacred.report import shocked_base, to_csv_bytes
    cart, _ = load_portfolio()
    out = run(cart, load_dpd(), Params(year=2030))
    sb = shocked_base(out)
    n, k = len(cart), len(out["results"])
    assert len(sb) == n * (k + 1)
    assert set(cart.columns) <= set(sb.columns) and {"pd_original", "pd_stress"} <= set(sb.columns)
    base = sb[sb.cenario_id == "BASE"]
    assert (base.pd_stress == base.pd_original).all()
    r = out["results"][0]
    x = sb[sb.cenario_id == r["sc"]["id"]].reset_index(drop=True)
    ok = x.choque_aplicado.to_numpy(bool)
    assert x.loc[ok, "pd_stress"].to_numpy() == pytest.approx(r["per"]["pd_estressada"].to_numpy()[ok])
    assert (x.loc[~ok, "pd_stress"] == x.loc[~ok, "pd_original"]).all()
    assert (x.loc[x.estagio_usado == 3, "choque_aplicado"] == False).all()  # noqa: E712
    back = pd.read_csv(_io.BytesIO(to_csv_bytes(sb, br=True)), sep=";", decimal=",", encoding="utf-8-sig")
    assert len(back) == len(sb) and back["pd_stress"].sum() == pytest.approx(sb["pd_stress"].sum())


def test_template_roundtrip_and_validation():
    import io as _io
    from climacred.template import template_xlsx, validate
    from climacred.io import read_table
    b = _io.BytesIO(template_xlsx(["Brasil"]))
    b.name = "modelo.xlsx"
    raw = read_table(b)
    assert raw["cnae"].tolist()[0] == "0115"
    assert validate(raw, ["Brasil"])[0][0] == "ok"
    b.seek(0)
    cart, bad = load_portfolio(b)
    assert len(cart) == 4 and not bad
    msgs = validate(pd.DataFrame({"cnae": ["0115"], "pd_12m": ["1.2"], "lgd": ["0.45"], "ead": ["10"]}), ["Brasil"])
    assert any(lv == "erro" and "decimal" in m for lv, m in msgs)


def test_cnae_subclass_rules_public_base_and_overrides():
    import io as _io
    import json
    from climacred.cnae import build_depara, parse_api, parse_concla_excel, read_overrides
    from climacred.config import cnae_rule
    assert cnae_rule("0910-6/00")[:2] == ("Crude Oil", "classe")
    assert cnae_rule("3511501")[1] == "subclasse"
    assert cnae_rule("111301")[0] == "Agriculture"          # zero à esquerda perdido
    assert cnae_rule("6201-5/01")[1] == "padrão (serviços)"
    ov = {"3511501": "Hydro electric", "4930": "Gas"}
    assert cnae_rule("3511-5/01", ov) == ("Hydro electric", "de-para do usuário", "3511501")
    assert cnae_rule("4930202", ov)[0] == "Gas"
    pub = parse_api(json.dumps([{"id": "0111301", "descricao": "CULTIVO DE ARROZ"},
                                {"id": "3511501", "descricao": "GERAÇÃO DE ENERGIA ELÉTRICA"}]))
    dp = build_depara(pub, ov)
    assert list(dp.setor_climacred) == ["Agriculture", "Hydro electric"] and list(dp.secao) == ["A", "D"]
    x = pd.DataFrame([["A", None, None, None, None, "AGRICULTURA"], [None, "01", None, None, None, "AGRICULTURA..."],
                      [None, None, None, "0111-3", "0111-3/01", "Cultivo de arroz"]])
    buf = _io.BytesIO()
    x.to_excel(buf, index=False, header=False)
    assert parse_concla_excel(buf.getvalue()).subclasse.tolist() == ["0111301"]
    f = _io.BytesIO("cnae;setor_ngfs\n3511-5/01;Wind\n99;Setor inexistente\n".encode())
    f.name = "m.csv"
    assert read_overrides(f) == {"3511501": "Wind"}
    cart, _ = load_portfolio()
    cart.loc[0, "cnae"] = "3511501"
    out = run(cart, load_dpd(), Params(cnae_map={"3511501": "Wind"}))
    c = out["portfolio"]
    assert c.loc[0, "sec"] == "Wind" or c.loc[0, "regra_setor"] == "setor_ngfs informado"


def test_classes_isic():
    from climacred.cnae import load_classes, build_depara_classes
    from climacred.config import cnae_to_sector
    c = load_classes()
    assert c is not None and len(c) == 672
    dp = build_depara_classes(c)
    assert (dp.setor_climacred != "").all()
    assert (dp.conferencia_isic == "verificar").sum() == 0
    assert cnae_to_sector("2721000") == "Batteries" and cnae_to_sector("2722801") == "Batteries"
    assert cnae_to_sector("0500301") == "Coal" and cnae_to_sector("3511501") == "Power Supply"


def test_read_overrides_accepts_app_outputs():
    import io as _io
    from climacred.cnae import build_depara_classes, load_classes, read_overrides
    from climacred.template import template_xlsx
    dp = build_depara_classes(load_classes())
    f = _io.BytesIO(dp.to_csv(index=False).encode("utf-8-sig")); f.name = "depara.csv"
    assert len(read_overrides(f)) == 672
    g = _io.BytesIO(template_xlsx(None, dp)); g.name = "modelo.xlsx"
    assert len(read_overrides(g)) == 672


def test_outputs_follow_run_choices():
    from climacred.creditrisk import CRParams, run_crplus
    from climacred.report import contracts_table, report_text, scenario_table
    cart, _ = load_portfolio()
    o = run(cart, load_dpd(), Params(mode="add", benefits=False, peak_by="pe"))
    o["crp"] = run_crplus(o, CRParams(bands_max=40))
    o["models"], o["cap_model"] = ("crp",), "crp"
    t = scenario_table(o)
    assert not any("ASRF" in c or "capital" in c.lower() or "Benefício" in c for c in t.columns)
    assert "delta_capital" not in contracts_table(o)
    md = report_text(o, "ex", "ill")
    assert "ASRF" not in md and "Δz" not in md
    o2 = run(cart, load_dpd(), Params(mode="dz"))
    o2["models"] = ("asrf",)
    assert "CreditRisk" not in report_text(o2, "ex", "ill")
