"""ClimaCred – estresse climático de carteira PJ com a ΔPD do CLIMACRED (cenários NGFS de curto prazo).

Execução local:  streamlit run app.py
"""
from __future__ import annotations

import datetime as dt
import io

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from climacred.article import build_article
from climacred.creditrisk import CRParams, run_crplus
from climacred.figures import fig_capital, fig_cdf_tail, fig_dpd_heatmap, fig_pd_rating, fig_sector_impact
from climacred.config import ANCHORS, INPUT_LAYOUT, MAP_ROWS, SECTOR_NAME, YEARS
from climacred.engine import Params, run
from climacred.io import DATA, find_local_ngfs, load_dpd, load_portfolio
from climacred.report import (MODEL_LABEL, cap_model, capital_compare, contracts_table, has_asrf, has_benefits, has_crp,
                              model_base, model_delta, models, worst_model)
from climacred.report import f3, has_pr, impact, money, pc, report_text, scenario_table, sector_table, to_excel, worst
from climacred.report import shocked_base, to_csv_bytes
from climacred.template import LAYOUT, template_csv, template_xlsx, validate
from climacred.io import read_table
from climacred.cnae import build_depara, build_depara_classes, depara_template, load_classes, load_public, read_overrides, read_public_sheet

st.set_page_config(page_title="ClimaCred – estresse climático", layout="wide")
RED, SLATE, GREY = "#e3120b", "#2e6f8e", "#8a979f"


def color(sc):
    t = sc.get("tipo", "")
    return SLATE if "Transição" in t else RED if ("Físico" in t) else GREY


@st.cache_data(show_spinner="Lendo a série do CLIMACRED…")
def cached_dpd(raw: bytes | None, name: str) -> dict:
    if raw is None:
        return load_dpd(None)
    buf = io.BytesIO(raw)
    buf.name = name
    return load_dpd(buf)


@st.cache_data(show_spinner=False, ttl=86400)
def _cnae_public():
    return load_public(allow_fetch=True)


@st.cache_data(show_spinner=False)
def _cnae_classes():
    return load_classes()


@st.cache_data(show_spinner=False)
def _cnae_sheet(raw: bytes):
    return read_public_sheet(raw)


def _tpl(countries: tuple = (), ov: tuple = ()) -> bytes:
    return _tpl_cached(countries, ov, CLASSES is not None)


@st.cache_data(show_spinner=False)
def _tpl_cached(countries: tuple, ov: tuple, has_classes: bool) -> bytes:
    dp = build_depara_classes(CLASSES, dict(ov) or None) if has_classes else None
    return template_xlsx(list(countries) or None, dp)


REF_LABEL = {"ngfs": "PD baseline do CLIMACRED (baseline_pd)",
             "ngfs+cart": "baseline_pd do CLIMACRED (média da carteira onde não há série)", "cart": "Média da carteira por setor (ponderada por EAD)",
             "fix": "Valor único informado"}

CLASSES = _cnae_classes()
CLS_SRC = "data/cnae20_classes_isic4.csv (IBGE, correspondência CNAE 2.0 x ISIC rev. 4)" if CLASSES is not None else ""
PUBLIC, PUB_SRC = _cnae_public()
CNAE_MAP: dict = {}

# ---------------- barra lateral ----------------
local = find_local_ngfs()
with st.sidebar:
    st.header("Entradas")
    up_cart = st.file_uploader("Carteira (CSV ou XLSX)", type=["csv", "txt", "xlsx"],
                               help="Use o modelo de layout: ele traz as colunas, o formato de cada uma e linhas de exemplo.")
    st.download_button("⬇ Modelo de layout da carteira (Excel)", _tpl(), "modelo_carteira_climacred.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch", key="tpl_side")
    up_dpd = st.file_uploader("Série do CLIMACRED (xlsx do IIASA ou CSV)", type=["csv", "txt", "xlsx"])
    with st.expander("De-para CNAE → setor (opcional)"):
        up_map = st.file_uploader("De-para próprio (CSV ou XLSX: cnae, setor_ngfs)", type=["csv", "txt", "xlsx", "xls"],
                                  help="Prevalece sobre o de-para padrão. Aceita subclasse (7 dígitos), classe (4 ou 5) ou "
                                       "divisão (2). O modelo está na aba De-para CNAE.")
        up_concla = st.file_uploader("Base pública da CNAE (planilha do IBGE)", type=["xlsx", "xls"],
                                     help="Correspondência CNAE 2.0 x ISIC rev. 4 (classes) ou estrutura detalhada da CNAE "
                                          "Subclasses. Só é preciso para substituir a base que acompanha o app.")
    st.header("Parâmetros")
    mode = st.radio("Aplicação da ΔPD ao contrato", ["dz", "add"], format_func=lambda m: {
        "dz": "Deslocamento Δz (preserva ordenação)", "add": "Soma direta em p.p. (como publicada)"}[m])
    ref, ref_fix, horizon = "ngfs", 0.0262, 1.0
    if mode == "dz":
        ref = st.radio("PD de referência para o Δz", ["ngfs", "cart", "fix"], format_func=REF_LABEL.get)
        if ref == "fix":
            ref_fix = st.number_input("PD de referência única (%)", 0.03, 50.0, 2.62, 0.01,
                                      help="PD sobre a qual a ΔPD do CLIMACRED é convertida em Δz, igual para todos os setores. "
                                           "Quanto menor, maior o choque.") / 100
        if st.toggle("Ajustar o Δz ao horizonte de 12 meses", value=False,
                     help="Converte a PD de referência e a PD de referência + ΔPD para 12 meses por intensidade de default "
                          "constante, PD₁ = 1 − (1 − PD_T)^(1/T), antes de medir o Δz. Premissa: o horizonte T da baseline_pd "
                          "do CLIMACRED, que deve ser documentado."):
            horizon = st.number_input("Horizonte T da baseline_pd do CLIMACRED (anos)", 1.0, 30.0, 5.0, 0.5, format="%.1f")
    benefits = st.toggle("Considerar benefícios (ΔPD negativa)", value=True,
                         help="Alguns setores têm ΔPD negativa no cenário (por exemplo, renováveis e siderurgia no Highway to "
                              "Paris), o que reduz a PD e o capital. Desligado, essas ΔPD são zeradas e o cenário só pode "
                              "aumentar o risco, leitura mais conservadora para o teste de estresse.")
    year = st.selectbox("Ano de avaliação", ["pico"] + YEARS, format_func=lambda y: "Pico de cada cenário" if y == "pico" else str(y))
    if up_cart is not None and st.session_state.get("pr_from_example"):
        st.session_state["pr_input"], st.session_state["pr_from_example"] = None, False
    pr_in = st.number_input("Patrimônio de Referência (R$ mi), opcional", min_value=1.0, value=None, step=10.0, key="pr_input",
                            placeholder="ex.: 1800",
                            help="Só serve para expressar o impacto como % do capital. Informe o PR do banco ou o capital "
                                 "alocado à carteira. Em branco, os resultados saem só em R$.")
    pr = float(pr_in) if pr_in else float("nan")
    irb_floor = st.number_input("Piso de PD (%)", 0.01, 1.0, 0.03, 0.01, format="%.2f",
                                help="Menor PD aceita, na base e no estresse. Basileia II: 0,03%; Basileia III (revisão final): 0,05%.") / 100
    cap_sel = st.radio("Modelo de capital", ["asrf", "crp", "ambos"],
                       format_func=lambda m: {"asrf": "ASRF – IRB (Basileia/BCB)", "crp": "CreditRisk+",
                                              "ambos": "Os dois (ASRF e CreditRisk+)"}[m],
                       help="Só o que for escolhido é calculado e aparece nos resultados, no relatório e nas exportações.")
    MODELS = ("asrf", "crp") if cap_sel == "ambos" else (cap_sel,)
    cap_mdl = cap_sel
    if cap_sel == "ambos":
        cap_mdl = st.radio("Capital de referência (título e % do PR)", ["asrf", "crp"],
                           format_func=lambda m: {"asrf": "ASRF – IRB", "crp": "CreditRisk+"}[m])
    irb_scale = 1.0
    if "asrf" in MODELS:
        with st.expander("ASRF / IRB (calibragem)"):
            irb_scale = st.number_input("Fator de escala sobre K", 1.00, 1.20, 1.00, 0.01, format="%.2f",
                                        help="Basileia II previa 1,06 para o IRB; 1,00 mantém K sem escala.")
    cr_conf, cr_vol, cr_w0, cr_sec, cr_svol, cr_bands = 0.999, 1.0, 0.0, "climacred", 1.0, 200
    if "crp" in MODELS:
        with st.expander("CreditRisk+ (calibragem)"):
            cr_conf = st.selectbox("Nível de confiança", [0.99, 0.995, 0.999, 0.9995], index=2, format_func=lambda x: f"{100 * x:.2f}%".replace(".", ","))
            cr_vol = st.slider("Volatilidade relativa da taxa de default (σ/μ)", 0.10, 3.00, 1.00, 0.05,
                               help="Desvio-padrão da taxa de inadimplência de cada fator dividido pela média. Quanto maior, mais "
                                    "pesada a cauda e maior a perda inesperada.")
            cr_w0 = st.slider("Peso idiossincrático (w₀)", 0.00, 1.00, 0.00, 0.05,
                              help="Parcela do risco de cada contrato sem ligação com fator setorial (Poisson puro).")
            cr_sec = st.radio("Fatores de risco", ["climacred", "single"], format_func=lambda x: {
                "climacred": "Um fator por setor CLIMACRED", "single": "Fator sistêmico único"}[x])
            cr_svol = st.number_input("Multiplicador de σ/μ no estresse", 0.5, 3.0, 1.0, 0.1,
                                      help="1,0 mantém a mesma volatilidade relativa no estresse; acima de 1 assume cauda mais pesada.")
            cr_bands = st.number_input("Bandas para a maior exposição", 20, 1000, 200, 20,
                                       help="Define a unidade de perda L₀ = maior LGD×EAD ÷ nº de bandas. Mais bandas, mais precisão.")

# ---------------- carteira: upload ou exemplo sob demanda ----------------
def _use_example():
    st.session_state["cart_mode"] = "ex"
    if not st.session_state.get("pr_input"):
        st.session_state["pr_input"], st.session_state["pr_from_example"] = 1800.0, True


def _drop_example():
    st.session_state["cart_mode"] = None
    if st.session_state.get("pr_from_example"):
        st.session_state["pr_input"], st.session_state["pr_from_example"] = None, False


cart_mode = "up" if up_cart is not None else st.session_state.get("cart_mode")
val_msgs = []
if up_concla is not None:
    try:
        _kind, _df = _cnae_sheet(up_concla.getvalue())
        if _kind == "classes":
            CLASSES, CLS_SRC = _df, f"planilha enviada ({up_concla.name}, correspondência CNAE 2.0 x ISIC rev. 4)"
        else:
            PUBLIC, PUB_SRC = _df, f"planilha enviada ({up_concla.name}, subclasses)"
    except Exception as e:  # noqa: BLE001
        st.sidebar.error(f"Não foi possível ler a planilha da CNAE: {e}")
if up_map is not None:
    try:
        CNAE_MAP = read_overrides(up_map)
    except Exception as e:  # noqa: BLE001
        st.sidebar.error(f"Não foi possível ler o de-para: {e}")
cart, bad = None, []
if cart_mode:
    try:
        cart, bad = load_portfolio(up_cart if cart_mode == "up" else None)
    except Exception as e:  # noqa: BLE001
        st.error(f"Não foi possível ler a carteira: {e}")
        st.stop()
try:
    if up_dpd is not None:
        data = cached_dpd(up_dpd.getvalue(), up_dpd.name)
    elif local is not None:
        data = cached_dpd(local.read_bytes(), local.name)
    else:
        data = cached_dpd(None, "")
except Exception as e:  # noqa: BLE001
    st.error(f"Não foi possível ler a série de ΔPD: {e}")
    st.stop()
dpd, scenarios = data["dpd"], data["scenarios"]
cart_src, dpd_src = (cart_mode or "none"), ("ill" if data["fonte"] == "ilustrativa" else "up")
countries = sorted(dpd["pais"].unique())
if cart_mode == "up":
    try:
        _b = io.BytesIO(up_cart.getvalue())
        _b.name = up_cart.name
        val_msgs = validate(read_table(_b), countries, CNAE_MAP or None, PUBLIC, CLASSES)
    except Exception as e:  # noqa: BLE001
        val_msgs = [("erro", f"Não foi possível conferir o layout: {e}")]
bra = [s for s in scenarios if s["id"] in set(dpd.loc[dpd.pais == "Brasil", "cenario"])]
with st.sidebar:
    fb = st.selectbox("País da série quando o contrato não tiver a sua", countries,
                      index=countries.index("Brasil") if "Brasil" in countries else 0)
    if bad:
        st.warning(f"{len(bad)} linhas ignoradas (ex.: {', '.join(map(str, bad[:5]))}).")
    if val_msgs:
        ne, na = sum(lv == "erro" for lv, _ in val_msgs), sum(lv == "aviso" for lv, _ in val_msgs)
        with st.expander(f"Conferência do layout: {ne} erro(s), {na} aviso(s)", expanded=ne > 0):
            for lv, msg in val_msgs:
                (st.error if lv == "erro" else st.warning if lv == "aviso" else st.success)(msg)
    if ref == "ngfs" and data["base"].empty:
        st.info("A série carregada não traz baseline_pd; o Δz usa a média da carteira por setor.")

# ---------------- execução sob demanda ----------------
def _sig(f):
    return None if f is None else (f.name, f.size)


run_key = (cart_mode, _sig(up_cart), _sig(up_dpd), local.name if local else None, mode, ref, round(ref_fix, 6), year, pr_in, fb,
           cr_conf, cr_vol, cr_w0, cr_sec, cr_svol, cr_bands, cap_mdl, MODELS, irb_floor, irb_scale, horizon, benefits,
           tuple(sorted(CNAE_MAP.items())))
with st.sidebar:
    st.divider()
    clicked = st.button("▶ Executar", type="primary", width="stretch", disabled=cart is None)
    if cart is None:
        st.caption("Carregue uma carteira ou use a de exemplo para executar.")
    elif st.session_state.get("run_key") not in (None, run_key):
        st.caption("Entradas ou parâmetros mudaram desde a última execução.")

if clicked and cart is not None:
    with st.spinner("Calculando perdas e capital em todos os cenários…"):
        _o = run(cart, data, Params(mode=mode, year=year, ref=ref, ref_fix=ref_fix, pr=pr, fallback_country=fb,
                                    pd_floor=irb_floor, irb_scale=irb_scale, horizon=horizon, benefits=benefits,
                                    cnae_map=CNAE_MAP or None, peak_by="total" if "asrf" in MODELS else "pe"))
        if "crp" in MODELS:
            _o["crp"] = run_crplus(_o, CRParams(conf=cr_conf, vol_ratio=cr_vol, w0=cr_w0, sectors=cr_sec, stress_vol=cr_svol,
                                                bands_max=int(cr_bands)))
        _o["models"], _o["cap_model"] = MODELS, cap_mdl
        st.session_state["out"] = _o
        st.session_state["run_key"] = run_key
        st.session_state.pop("artigo_pdf", None)

if cart is None or st.session_state.get("run_key") != run_key:
    st.title("ClimaCred – estresse climático da carteira PJ")
    st.markdown(
        "Aplica a variação de PD por setor do modelo **CLIMACRED** (cenários de curto prazo do NGFS) à carteira e mede o impacto "
        "em **perda esperada** e **capital econômico**.")
    if cart is not None and st.session_state.get("run_key") is not None:
        st.info("As entradas ou os parâmetros mudaram desde a última execução. Clique em **▶ Executar**, na barra lateral, para atualizar os resultados.")

    with st.container(border=True):
        st.markdown("**1. Carteira de crédito**")
        if cart is None:
            st.write("Nenhuma carteira carregada. Envie um CSV ou XLSX na barra lateral ou use a carteira de exemplo.")
            st.button("Usar carteira de exemplo (fictícia)", on_click=_use_example)
            st.markdown("**Vai subir a sua carteira?** Baixe o modelo, preencha a aba *carteira* e envie o arquivo na barra "
                        "lateral. O modelo traz as colunas, o formato de cada uma, linhas de exemplo e as listas de setores "
                        "e países aceitos.")
            t1, t2, _ = st.columns([1.3, 1, 1.2])
            t1.download_button("⬇ Modelo de layout (Excel)", _tpl(tuple(countries), tuple(sorted(CNAE_MAP.items()))), "modelo_carteira_climacred.xlsx",
                               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch",
                               type="primary", key="tpl_main")
            t2.download_button("⬇ Modelo de layout (CSV)", template_csv(), "modelo_carteira_climacred.csv", "text/csv",
                               width="stretch", key="tpl_csv")
            with st.expander("Ver as colunas do layout"):
                st.dataframe(pd.DataFrame(LAYOUT, columns=["Coluna", "Obrigatoriedade", "Tipo", "Formato e unidade",
                                                           "Descrição", "Exemplo"]), hide_index=True, width="stretch")
                st.caption("* Informe cnae ou setor_ngfs (ao menos um). PD e LGD em decimal; EAD e provisão em R$ milhões.")
        else:
            orig = up_cart.name if cart_mode == "up" else "carteira de exemplo, fictícia"
            n = f"{len(cart):,}".replace(",", ".")
            st.write(f"✓ {orig}: {n} contratos, EAD de {money(cart['ead'].sum())}.")
            for lv, msg in val_msgs:
                (st.error if lv == "erro" else st.warning if lv == "aviso" else st.success)(msg)
            if cart_mode == "ex":
                st.button("Remover carteira de exemplo", on_click=_drop_example)
    with st.container(border=True):
        st.markdown("**2. Série de ΔPD por setor**")
        if dpd_src == "ill":
            st.write("⚠ Série ilustrativa, só para demonstração. Para resultados reais, envie o arquivo CLIMACRED na barra lateral "
                     "ou salve-o em `data/ngfs/`.")
        else:
            origem = "enviado na barra lateral" if up_dpd is not None else "lido automaticamente de data/ngfs/"
            st.write(f"✓ Série oficial do CLIMACRED (NGFS Phase 5 Short-Term, IIASA): arquivo {data['fonte']}, {origem}.")
        st.caption(f"{len(bra)} cenários com série para o Brasil: " + ", ".join(s["nome"] for s in bra) + ". "
                   + ("Os demais cenários do arquivo cobrem outras regiões e só afetam exposições nesses países."
                      if len(scenarios) > len(bra) else ""))
    with st.container(border=True):
        st.markdown("**3. Parâmetros e execução**")
        st.write("Ajuste na barra lateral a forma de aplicar a ΔPD, a PD de referência e o ano de avaliação. O Patrimônio de "
                 "Referência é opcional: informe-o para ver o impacto em % do capital. Depois, clique em **▶ Executar**, "
                 "no fim da barra lateral.")
    st.stop()

out = st.session_state["out"]
B, R = out["base"], out["results"]
MDL = cap_model(out)
MLAB = MODEL_LABEL[MDL]
W = worst_model(out)
DW, MB = model_delta(out, W), model_base(out)

# ---------------- cabeçalho ----------------
st.title(f"{W['sc']['nome']}: impacto de {impact(DW['dtot'], pr)} em {YEARS[W['yi']]}")
st.write(f"Capital de referência: **{MLAB}**. No pior cenário, a perda esperada da carteira PJ sobe {money(DW['dpe'])} e a "
         f"perda inesperada {money(DW['dpi'])}, com PD média ponderada de {pc(B['pdw'])} para {pc(W['ev']['pd_media'])}.")
_bens = [(r, model_delta(out, r)) for r in R if model_delta(out, r)["ben"] < -1e-9]
if _bens:
    st.info("Impacto líquido de benefícios setoriais: "
            + "; ".join(f"{r['sc']['nome']}, acréscimo de {money(d['acr'])} e benefício de {money(-d['ben'])} "
                        f"({r['ev']['n_ben']} contratos com ΔPD negativa)" for r, d in _bens)
            + ". O seletor na barra lateral permite desconsiderar os benefícios.")
elif not benefits:
    st.caption("Benefícios desconsiderados: ΔPD negativas zeradas; o impacto corresponde ao acréscimo.")
if dpd_src == "ill":
    st.warning("ΔPD ilustrativa: carregue o arquivo CLIMACRED do NGFS Scenario Explorer (IIASA) ou salve-o em data/ngfs/.")
ru = {r["ref_used"] for r in R}
st.caption(f"Série: {data['fonte']} · aplicação: {'Δz' if mode == 'dz' else 'soma direta'}"
           + (f" · referência do Δz: {', '.join(REF_LABEL[x] for x in ru)}" if mode == "dz" else "")
           + (f" · Δz anualizado (T = {horizon:.1f} anos)".replace(".", ",") if mode == "dz" and horizon > 1 else "")
           + (f" · {B['n_def']} contratos em estágio 3 ({money(B['ead_def'])} de EAD) sem choque de PD" if B.get("n_def") else "")
           + (f" · cenários sem série para os países da carteira: {', '.join(s['id'] for s in out['skipped'])}" if out["skipped"] else ""))
k = st.columns(6)
for col, (v, lab) in zip(k, [(f3(B["ead"] / 1000), "EAD (R$ bi)"), (f3(MB["pe"]), "PE base"),
                             (f3(MB["pi"]), f"PI base ({MLAB})"), ("+" + f3(DW["dpe"]), "Δ PE, pior cenário"),
                             ("+" + f3(DW["dpi"]), "Δ PI, pior cenário"),
                             ((pc(DW["dtot"] / pr), "Δ CEA % PR") if has_pr(pr) else ("+" + f3(DW["dtot"]), "Δ CEA (PE + PI)"))]):
    col.metric(lab, v)

c1, c2 = st.columns(2)
with c1:
    names = [f"{r['sc']['curto']} ({YEARS[r['yi']]})" for r in R]
    dv, xt = (pr / 100, "% do PR") if has_pr(pr) else (1.0, "R$ mi")
    fig = go.Figure([go.Bar(y=names, x=[model_delta(out, r)["dpe"] / dv for r in R], name="Δ perda esperada", orientation="h",
                            marker_color=RED),
                     go.Bar(y=names, x=[model_delta(out, r)["dpi"] / dv for r in R], name=f"Δ perda inesperada ({MLAB})",
                            orientation="h", marker_color=SLATE)])
    if _bens:
        fig.add_trace(go.Scatter(y=names, x=[model_delta(out, r)["acr"] / dv for r in R], name="Acréscimo (sem benefícios)",
                                 mode="markers", marker=dict(symbol="line-ns-open", size=16, color="black", line=dict(width=2))))
    fig.update_layout(barmode="relative", title=f"Δ CEA por cenário – {MLAB} ({xt})", xaxis_title=xt, height=380,
                      yaxis=dict(autorange="reversed"), margin=dict(l=10, r=10, t=50, b=10), legend=dict(orientation="h", y=-0.2),
                      separators=",.")
    st.plotly_chart(fig, width="stretch")
with c2:
    y = out["yearly"][out["yearly"].modo == mode]
    fig = go.Figure()
    for r in R:
        s = y[y.cenario == r["sc"]["id"]]
        fig.add_trace(go.Scatter(x=s.ano, y=s.dpe, name=r["sc"]["curto"], mode="lines+markers",
                                 line=dict(color=color(r["sc"]), dash="dash" if r["sc"]["id"] in ("SWUC", "DIRE") else "solid")))
    fig.update_layout(title="Perda esperada incremental por ano (R$ mi)", height=380, margin=dict(l=10, r=10, t=50, b=10),
                      legend=dict(orientation="h", y=-0.2), separators=",.")
    st.plotly_chart(fig, width="stretch")

# ---------------- abas ----------------
TAB_NAMES = ["Cenários"] + (["CreditRisk+"] if has_crp(out) else []) + ["Setores", "Contratos", "Exportar base",
              "Base de entrada", "De-para CNAE", "Tabela ΔPD", "Metodologia", "Relatório"]
_tabs = st.tabs(TAB_NAMES)
T = dict(zip(TAB_NAMES, _tabs))
fmt_cols = {"PD média": pc, "Impacto líquido % PR": pc, "EAD com ΔPD": pc}
_aval = ("pico de cada cenário (maior " + ("soma de Δ PE e Δ capital ASRF" if has_asrf(out) else "Δ PE") + ")"
         if year == "pico" else year)

with T["Cenários"]:
    if len(models(out)) == 2:
        st.subheader("Capital econômico: ASRF (IRB) × CreditRisk+")
        cc = capital_compare(out)
        st.dataframe(cc.style.format({c_: f3 for c_ in cc.columns if c_ not in ("Cenário", "Ano")}, na_rep="–"),
                     hide_index=True, width="stretch")
        st.caption("CEA = PE + PI. No ASRF, PI = K·EAD (fórmula IRB de Basileia, adotada pelo BCB na Resolução BCB nº 303/2023), "
                   "somado contrato a contrato; no CreditRisk+, PI = quantil − média da distribuição de perdas da carteira. "
                   f"O capital de referência ({MLAB}) é escolhido na barra lateral. Valores em R$ mi.")
    st.subheader("Perdas e capital ASRF por cenário" if has_asrf(out) else "Perda esperada por cenário")
    t = scenario_table(out)
    st.dataframe(t.style.format({c: fmt_cols.get(c, f3) for c in t.columns if c not in ("Cenário", "Ano")}, na_rep="–"),
                 hide_index=True, width="stretch")
    st.caption(f"Ano de avaliação: {_aval}. Aplicação: {'Δz' if mode == 'dz' else 'soma direta'}. Valores em R$ mi."
               + ("" if has_asrf(out) else " O capital pelo CreditRisk+ está na aba CreditRisk+."))

if has_crp(out):
  with T["CreditRisk+"]:
    crp = out["crp"]
    cb, cpar = crp["base"], crp["params"]
    st.subheader("Capital econômico pelo CreditRisk+: CEA = PE + PI")
    st.caption(f"Confiança {100 * cpar.conf:.2f}%".replace(".", ",") + f" · σ/μ = {f3(cpar.vol_ratio)} · w₀ = {f3(cpar.w0)} · "
               + ("um fator por setor CLIMACRED" if cpar.sectors == "climacred" else "fator sistêmico único")
               + f" · multiplicador de σ/μ no estresse = {f3(cpar.stress_vol)} · unidade de perda L₀ = R$ {f3(crp['L0'])} mi")
    m_ = st.columns(3)
    m_[0].metric("PE base", money(cb["pe"]))
    m_[1].metric("PI base", money(cb["pi"]))
    m_[2].metric("CEA base", money(cb["cea"]))
    rows = []
    for r in R:
        x = crp["cen"][r["sc"]["id"]]
        _d = model_delta(out, r, "crp")
        rows.append({"Cenário": r["sc"]["nome"], "Ano": str(YEARS[r["yi"]]), "PE stress": x["pe"], "PI stress": x["pi"],
                     "CEA stress": x["cea"], "Δ PE": x["pe"] - cb["pe"], "Δ PI": x["pi"] - cb["pi"],
                     **({"Acréscimo": _d["acr"], "Benefício": _d["ben"]} if has_benefits(out) else {}),
                     "Δ CEA": x["cea"] - cb["cea"],
                     "Δ CEA % PR": (x["cea"] - cb["cea"]) / pr if has_pr(pr) else float("nan")})
    tcr = pd.DataFrame(rows)
    if not has_pr(pr):
        tcr = tcr.drop(columns=["Δ CEA % PR"])
    st.dataframe(tcr.style.format({c: (pc if "%" in c else f3) for c in tcr.columns if c not in ("Cenário", "Ano")}),
                 hide_index=True, width="stretch")
    st.markdown("**Simulação de capital: base × estresse**")
    ids = [r["sc"]["id"] for r in R]
    rmap = {r["sc"]["id"]: r for r in R}
    dflt = max(ids, key=lambda i: crp["cen"][i]["cea"] - cb["cea"])
    sel = st.selectbox("Cenário de estresse", ids, index=ids.index(dflt), key="cr_fig_sc",
                       format_func=lambda i: f"{rmap[i]['sc']['nome']} ({YEARS[rmap[i]['yi']]})")
    nome_sel = f"{rmap[sel]['sc']['nome']} ({YEARS[rmap[sel]['yi']]})"
    figc = fig_capital(crp, sel, nome_sel, mono=False)
    st.pyplot(figc, width="stretch")
    bufc, bufm = io.BytesIO(), io.BytesIO()
    figc.savefig(bufc, format="png", dpi=220, bbox_inches="tight")
    fig_capital(crp, sel, nome_sel, mono=True).savefig(bufm, format="png", dpi=300, bbox_inches="tight")
    g1, g2, _ = st.columns([1, 1, 2])
    g1.download_button("Baixar figura (PNG, cor)", bufc.getvalue(), f"capital_{sel}.png", "image/png", width="stretch")
    g2.download_button("Baixar figura (PNG, P&B)", bufm.getvalue(), f"capital_{sel}_pb.png", "image/png", width="stretch")
    wid = max(R, key=lambda r: crp["cen"][r["sc"]["id"]]["cea"])["sc"]
    xw = crp["cen"][wid["id"]]
    fig = go.Figure()
    for nm_, d_, col, dash in [("Base", cb, GREY, "solid"), (wid["curto"], xw, RED, "solid")]:
        L = np.arange(len(d_["dist"])) * crp["L0"]
        fig.add_trace(go.Scatter(x=L, y=np.cumsum(d_["dist"]), name=f"{nm_}: distribuição acumulada", line=dict(color=col, dash=dash)))
        fig.add_vline(x=d_["quantil"], line=dict(color=col, dash="dot"))
    fig.update_layout(title=f"Distribuição acumulada da perda – base × {wid['curto']} (linhas pontilhadas: quantil de "
                            f"{100 * cpar.conf:.2f}%)".replace(".", ","), xaxis_title="Perda (R$ mi)", yaxis_title="Probabilidade acumulada",
                      yaxis=dict(range=[0.9, 1.0005]), height=380, margin=dict(l=10, r=10, t=50, b=10), separators=",.",
                      legend=dict(orientation="h", y=-0.25))
    st.markdown("**Cauda da distribuição acumulada, base e todos os cenários**")
    st.pyplot(fig_cdf_tail(crp, R, mono=False), width="stretch")
    with st.expander("Distribuição acumulada (interativa)"):
        st.plotly_chart(fig, width="stretch")
    with st.expander("Fatores setoriais da carteira de base (μ, σ, α, β)"):
        ft = cb["fatores"].assign(fator=lambda d: d.fator.map(lambda x: SECTOR_NAME.get(x, x))).sort_values("mu", ascending=False)
        st.dataframe(ft.rename(columns={"fator": "Fator", "contratos": "Contratos", "mu": "μ (nº esperado de defaults)",
                                        "sigma": "σ", "alpha": "α = μ²/σ²", "beta": "β = σ²/μ", "pe": "PE (R$ mi)"})
                     .style.format(f3, subset=["μ (nº esperado de defaults)", "σ", "α = μ²/σ²", "β = σ²/μ", "PE (R$ mi)"]),
                     hide_index=True, width="stretch")
    if has_asrf(out):
        st.caption("O ASRF (aba Cenários) mede o capital contrato a contrato, supondo carteira infinitamente granular. O CreditRisk+ "
                   "mede a carteira inteira, captando concentração em nomes e setores; os dois são complementares.")

with T["Setores"]:
    s = sector_table(out)
    st.subheader(f"{s.index[0]} concentra a maior perda incremental")
    st.dataframe(s.style.format(f3).background_gradient(cmap="Reds", subset=[c for c in s.columns if c != "EAD"]),
                 width="stretch")
    st.caption("Perda esperada incremental por setor e cenário (R$ mi).")
    g1, g2 = st.columns(2) if has_asrf(out) else (None, st.container())
    if has_asrf(out):
        with g1:
            st.markdown("**Impacto líquido (Δ PE + Δ K·EAD) por setor, R$ mi**")
            st.pyplot(fig_sector_impact(out, mono=False), width="stretch")
            if has_benefits(out):
                st.caption("Valores negativos, em itálico, são benefícios.")
    with g2:
        st.markdown(f"**ΔPD do CLIMACRED (p.p.), {fb}, no ano de avaliação**")
        st.pyplot(fig_dpd_heatmap(out, data, mono=False), width="stretch")

with T["Contratos"]:
    st.subheader(f"Contratos mais afetados em {W['sc']['nome']}, {YEARS[W['yi']]}")
    _cap = has_asrf(out)
    top = W["per"].assign(total=W["per"].delta_pe + (W["per"].delta_capital if _cap else 0)).nlargest(15, "total")
    top = top.assign(setor=top.setor.map(SECTOR_NAME))[["id_contrato", "cliente", "setor", "rating", "ead", "delta_pd_pp",
                                                        "pd_base", "pd_estressada", "delta_pe"] + (["delta_capital"] if _cap else [])]
    st.dataframe(top.style.format({"ead": f3, "delta_pd_pp": f3, "pd_base": pc, "pd_estressada": pc, "delta_pe": f3,
                                   "delta_capital": f3}, subset=[c_ for c_ in top.columns if c_ in
                                   ("ead", "delta_pd_pp", "pd_base", "pd_estressada", "delta_pe", "delta_capital")]),
                 hide_index=True, width="stretch")
    st.markdown("**PD média por rating, base × cenários (escala logarítmica)**")
    st.pyplot(fig_pd_rating(out, mono=False), width="stretch")

with T["Exportar base"]:
    _p = out["params"]
    st.subheader("Base com o choque aplicado")
    st.write("Arquivo para a área que calcula o capital: a carteira de entrada completa, com a **PD original** e a **PD "
             "estressada** de cada contrato em cada cenário. A área aplica os próprios parâmetros de capital sobre essas PDs.")
    st.caption(f"Configuração desta execução: aplicação por {'Δz' if _p.mode == 'dz' else 'soma direta'}"
               + (f", horizonte T = {_p.horizon:g}".replace(".", ",") if _p.mode == "dz" and _p.horizon > 1 else "")
               + f", benefícios {'considerados' if _p.benefits else 'desconsiderados'}, ano de avaliação "
               + ("de maior impacto de cada cenário" if _p.year == "pico" else str(_p.year))
               + ". Para mudar, ajuste a barra lateral e execute de novo.")

    st.markdown("##### 1. Cenários")
    _cols = st.columns(3)
    sc_sel = []
    for i_, r in enumerate(R):
        cov = r["ev"]["cobertura"]
        lab = f"{r['sc']['curto']} ({YEARS[r['yi']]})"
        if _cols[i_ % 3].checkbox(lab, value=cov > 0, key=f"exp_{r['sc']['id']}",
                                  help=f"{r['sc']['nome']}: {pc(cov)} da EAD com série neste cenário."):
            sc_sel.append(r["sc"]["id"])
    inc_base = st.checkbox("Incluir também a carteira sem choque (cenário BASE)", value=True,
                           help="Permite calcular base e estresse a partir do mesmo arquivo.")

    st.markdown("##### 2. Formato do arquivo")
    fmt = st.radio("Formato", ["Para sistemas e Python: separador vírgula, decimal com ponto",
                               "Para abrir no Excel em português: separador ponto e vírgula, decimal com vírgula"],
                   index=0, label_visibility="collapsed")
    fmt_br = fmt.startswith("Para abrir")

    st.markdown("##### 3. Conferir e baixar")
    if not sc_sel and not inc_base:
        st.warning("Selecione ao menos um cenário ou a carteira sem choque.")
    else:
        sb = shocked_base(out, sc_sel, inc_base)
        shocked = sb[sb.cenario_id != "BASE"]
        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Linhas", f"{len(sb):,}".replace(",", "."))
        k2.metric("Contratos", f"{sb['id_contrato'].nunique():,}".replace(",", "."))
        k3.metric("Cenários", len(sc_sel) + (1 if inc_base else 0))
        k4.metric("Linhas com choque", f"{int(shocked['choque_aplicado'].sum()):,}".replace(",", "."))
        fname = (f"climacred_base_choque_{'dz_T' + str(int(_p.horizon)) if _p.mode == 'dz' else 'soma'}"
                 f"_{dt.date.today():%Y%m%d}.csv")
        st.download_button(f"⬇ Baixar {fname}", to_csv_bytes(sb, fmt_br), file_name=fname, mime="text/csv",
                           type="primary", width="stretch")
        with st.expander("Pré-visualizar (10 primeiras linhas com choque)"):
            prev = (shocked[shocked.choque_aplicado] if len(shocked) else sb).head(10)
            st.dataframe(prev[["id_contrato", "cenario", "ano", "setor_climacred", "estagio_usado", "delta_pd_pp", "delta_z",
                               "pd_original", "pd_stress"]]
                         .style.format({"pd_original": pc, "pd_stress": pc, "delta_pd_pp": f3, "delta_z": f3}, na_rep="–"),
                         hide_index=True, width="stretch")
    with st.expander("Dicionário das colunas acrescentadas"):
        st.markdown(
            "| Coluna | Conteúdo |\n|---|---|\n"
            "| *colunas da base de entrada* | Mantidas sem alteração (id_contrato, cnae, pd_12m, lgd, ead, prazo_anos, provisao, estagio…) |\n"
            "| cenario_id, cenario, ano | Cenário do NGFS e ano de avaliação; BASE é a carteira sem choque |\n"
            "| setor_climacred | Setor do CLIMACRED atribuído ao contrato |\n"
            "| estagio_usado | Estágio considerado (estágio 3 não recebe choque) |\n"
            "| metodo, horizonte_T, beneficios | Configuração usada para gerar a PD estressada |\n"
            "| pd_ref | PD de referência do Δz (baseline do CLIMACRED ou média da carteira) |\n"
            "| delta_pd_pp | ΔPD do setor no cenário, em pontos percentuais |\n"
            "| delta_z | Deslocamento aplicado na escala latente (vazio na soma direta) |\n"
            "| choque_aplicado | Verdadeiro quando o contrato recebeu choque |\n"
            "| **pd_original** | PD de 12 meses informada na base de entrada |\n"
            "| **pd_stress** | PD estressada; igual a pd_original quando não há choque |")

with T["Base de entrada"]:
    c = out["portfolio"]
    nm = c[c.sec.isna()]
    H = lambda n: 38 + 35 * n  # altura que mostra a tabela inteira, sem rolagem interna

    # 1. A carteira carregada, em números
    st.subheader("Carteira carregada" + (" (exemplo fictício)" if cart_src == "ex" else ""))
    m = st.columns(5)
    m[0].metric("Contratos", f"{len(c):,}".replace(",", "."))
    m[1].metric("EAD (R$ mi)", f3(B["ead"]))
    m[2].metric("PD média (pond. EAD)", pc(B["pdw"]))
    m[3].metric("Provisão (R$ mi)", f3(c.provisao.sum()))
    m[4].metric("EAD com setor mapeado", pc(1 - nm.ead.sum() / B["ead"]))
    if len(nm):
        st.warning(f"{len(nm)} contratos sem setor mapeado (EAD R$ {f3(nm.ead.sum())} mi) ficam sem choque. "
                   "Corrija o CNAE ou preencha a coluna setor_ngfs.")
        st.dataframe(nm[["id_contrato", "cliente", "cnae", "setor_ngfs", "ead"]], hide_index=True, width="stretch")

    # 2. Composição por setor
    comp = (c.assign(setor=c.sec.map(SECTOR_NAME).fillna("Sem mapeamento"))
            .groupby("setor").agg(contratos=("id_contrato", "size"), ead=("ead", "sum"),
                                  pd_media=("pdb", lambda s: (s * c.loc[s.index, "ead"]).sum() / c.loc[s.index, "ead"].sum()))
            .sort_values("ead"))
    fig = go.Figure(go.Bar(x=comp.ead, y=comp.index, orientation="h", marker_color=SLATE,
                           text=[f3(v) for v in comp.ead], textposition="outside", cliponaxis=False,
                           customdata=comp[["contratos", "pd_media"]].to_numpy(),
                           hovertemplate="%{y}<br>EAD R$ %{x:,.3f} mi<br>%{customdata[0]} contratos<br>PD média %{customdata[1]:.3%}<extra></extra>"))
    fig.update_layout(title="EAD por setor CLIMACRED (R$ mi)", height=max(320, 28 * len(comp) + 80),
                      margin=dict(l=10, r=60, t=50, b=10), separators=",.", xaxis=dict(showgrid=False, showticklabels=False))
    st.plotly_chart(fig, width="stretch")

    # 3. Layout do arquivo de entrada
    st.subheader("Como montar o arquivo da carteira")
    st.markdown("Um contrato por linha, em **CSV** (vírgula ou ponto e vírgula) ou **XLSX**. Decimal com ponto ou vírgula; "
                "taxas em decimal (0,012 = 1,200%). ● obrigatória · ○ opcional.")
    lay = pd.DataFrame(INPUT_LAYOUT, columns=["Coluna", "Tipo", "Descrição", "Exemplo"])
    lay["Coluna"] = [("**" if "opcional" not in t else "") + col for col, t in zip(lay.Coluna, lay.Tipo)]
    lay["Coluna"] = lay["Coluna"].str.replace("**", "● ", regex=False).str.replace(r"^(?!●)", "○ ", regex=True)
    st.dataframe(lay, hide_index=True, width="stretch", height=H(len(lay)), column_config={
        "Coluna": st.column_config.TextColumn(width="small", help="● obrigatória · ○ opcional"),
        "Tipo": st.column_config.TextColumn(width="small"),
        "Descrição": st.column_config.TextColumn(width="large"),
        "Exemplo": st.column_config.TextColumn(width="medium")})
    b0, b1, b2, _ = st.columns([1.2, 1, 1, 0.8])
    b0.download_button("⬇ Modelo de layout (Excel)", _tpl(tuple(countries), tuple(sorted(CNAE_MAP.items()))), "modelo_carteira_climacred.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", width="stretch", key="tpl_tab")
    b1.download_button("⬇ Modelo de layout (CSV)", template_csv(), "modelo_carteira_climacred.csv", "text/csv",
                       width="stretch", key="tpl_tab_csv")
    b2.download_button("Baixar carteira de exemplo (CSV)", (DATA / "carteira_exemplo.csv").read_bytes(),
                       "carteira_exemplo.csv", "text/csv", width="stretch")

    # 4. De-para e prévia, recolhidos
    with st.expander("De-para CNAE → setor CLIMACRED"):
        st.caption("A classe de 4 dígitos tem precedência sobre a divisão. A coluna setor_ngfs, se preenchida, prevalece sobre o CNAE "
                   "— use-a para geradoras (Hydro electric, Wind, PV, Gas Fired) e usinas de etanol (Biofuels).")
        mp = pd.DataFrame([(a_, b_, SECTOR_NAME[b_]) for a_, b_ in MAP_ROWS], columns=["CNAE", "Setor CLIMACRED", "Descrição"])
        st.dataframe(mp, hide_index=True, width="stretch", height=H(len(mp)),
                     column_config={"CNAE": st.column_config.TextColumn(width="medium")})
    with st.expander("Prévia da carteira (primeiras 20 linhas)"):
        pv = c.head(20).assign(setor=lambda d: d.sec.map(SECTOR_NAME))[
            ["id_contrato", "cliente", "cnae", "setor", "pais", "uf", "rating", "pd_12m", "lgd", "ead", "prazo_anos", "provisao"]]
        st.dataframe(pv, hide_index=True, width="stretch", height=H(len(pv)), column_config={
            "pd_12m": st.column_config.NumberColumn("PD 12m", format="percent"),
            "lgd": st.column_config.NumberColumn("LGD", format="percent"),
            "ead": st.column_config.NumberColumn("EAD (R$ mi)", format="%.3f"),
            "prazo_anos": st.column_config.NumberColumn("Prazo (anos)", format="%.1f"),
            "provisao": st.column_config.NumberColumn("Provisão (R$ mi)", format="%.3f")})

with T["De-para CNAE"]:
    st.subheader("De-para CNAE → setor CLIMACRED")
    st.write("Cada contrato recebe o setor pela regra mais detalhada disponível: o setor informado em setor_ngfs, o de-para "
             "próprio carregado na barra lateral, a subclasse, a classe e, por fim, a divisão da CNAE. Toda subclasse "
             "(7 dígitos) segue a classe a que pertence. A tabela abaixo cobre as 672 classes da CNAE 2.0 com a "
             "correspondência oficial do IBGE para a ISIC rev. 4, classificação sobre a qual os setores do GEM-E3/CLIMACRED "
             "são definidos, e confere se o setor atribuído pela CNAE coincide com o setor pela ISIC.")
    cpt = out["portfolio"]
    if "regra_setor" in cpt:
        cov = (cpt.assign(r=cpt.regra_setor).groupby("r").agg(contratos=("id_contrato", "size"), ead=("ead", "sum"))
               .sort_values("ead", ascending=False))
        cov["% da EAD"] = cov.ead / cov.ead.sum()
        st.markdown("**Como a carteira foi classificada**")
        st.dataframe(cov.rename_axis("Regra usada").reset_index()
                     .style.format({"ead": money, "% da EAD": pc}), hide_index=True, width="stretch")
        semsec = cpt[cpt.sec.isna()]
        if len(semsec):
            st.warning(f"{len(semsec)} contratos sem setor ({money(semsec.ead.sum())} de EAD) não recebem choque. Informe "
                       "setor_ngfs ou inclua o CNAE no de-para próprio.")
    if CNAE_MAP:
        st.success(f"De-para próprio ativo: {len(CNAE_MAP)} códigos.")
    st.markdown("**De-para por classe da CNAE 2.0, com conferência pela ISIC rev. 4**")
    if CLASSES is None:
        st.info("A base de classes não foi encontrada (data/cnae20_classes_isic4.csv). Envie a planilha do IBGE "
                "\"Correspondência CNAE 2.0 x ISIC rev. 4\" na barra lateral. O de-para continua a funcionar por classe e divisão.")
    else:
        dp = build_depara_classes(CLASSES, CNAE_MAP or None)
        st.caption(f"Origem: {CLS_SRC}.")
        m1, m2, m3, m4 = st.columns(4)
        m1.metric("Classes", len(dp))
        m2.metric("Consistentes com a ISIC", int((dp.conferencia_isic == "consistente").sum()))
        m3.metric("Divergências explicadas", int((dp.conferencia_isic == "divergência explicada").sum()))
        m4.metric("A verificar", int((dp.conferencia_isic == "verificar").sum()))
        f1, f2 = st.columns([3, 1.4])
        q = f1.text_input("Buscar por código, descrição ou setor", placeholder="3511, energia, Coal…")
        only = f2.checkbox("Só divergências com a ISIC", value=False)
        view = dp[dp.conferencia_isic != "consistente"] if only else dp
        if q:
            qq = q.strip().lower()
            dig = "".join(ch for ch in qq if ch.isdigit())
            mask = (view.descricao.str.lower().str.contains(qq, regex=False)
                    | view.setor_climacred.str.lower().str.contains(qq, regex=False)
                    | view.setor_pt.str.lower().str.contains(qq, regex=False))
            if dig:
                mask |= view.classe.str.startswith(dig[:5])
            view = view[mask]
        st.dataframe(view[["classe_fmt", "descricao", "secao", "isic", "setor_climacred", "setor_pt", "regra",
                           "setor_pela_isic", "conferencia_isic", "nota"]]
                     .rename(columns={"classe_fmt": "Classe", "descricao": "Descrição (IBGE)", "secao": "Seção",
                                      "isic": "ISIC rev. 4", "setor_climacred": "Setor CLIMACRED", "setor_pt": "Nome em português",
                                      "regra": "Regra", "setor_pela_isic": "Setor pela ISIC",
                                      "conferencia_isic": "Conferência", "nota": "Nota"}),
                     hide_index=True, width="stretch", height=380)
        d1, d2 = st.columns(2)
        d1.download_button("⬇ De-para por classe com ISIC (CSV)", dp.to_csv(index=False).encode("utf-8-sig"),
                           "depara_cnae_classes_isic.csv", "text/csv", width="stretch")
        d2.download_button("⬇ Modelo de de-para próprio (CSV)", depara_template(), "modelo_depara_cnae.csv", "text/csv",
                           width="stretch")
    if PUBLIC is not None:
        with st.expander(f"Subclasses da CNAE 2.3 ({PUB_SRC})"):
            dps = build_depara(PUBLIC, CNAE_MAP or None)
            st.dataframe(dps[["subclasse_fmt", "descricao", "setor_climacred", "regra"]]
                         .rename(columns={"subclasse_fmt": "Subclasse", "descricao": "Descrição (IBGE)",
                                          "setor_climacred": "Setor CLIMACRED", "regra": "Regra"}),
                         hide_index=True, width="stretch", height=320)
            st.download_button("⬇ De-para por subclasse (CSV)", dps.to_csv(index=False).encode("utf-8-sig"),
                               "depara_cnae_subclasses.csv", "text/csv")
    st.caption("A CNAE não identifica a fonte da geração elétrica (3511-5/01) nem veículos elétricos, painéis solares ou "
               "equipamentos eólicos. Nesses casos, informe setor_ngfs no contrato ou use o de-para próprio.")

with T["Tabela ΔPD"]:
    a1, a2 = st.columns(2)
    sc_sel = a1.selectbox("Cenário", [s["id"] for s in scenarios], format_func=lambda i: next(s["nome"] for s in scenarios if s["id"] == i))
    pa_opts = sorted(dpd[dpd.cenario == sc_sel].pais.unique())
    pa_sel = a2.selectbox("País/região", pa_opts, index=pa_opts.index(fb) if fb in pa_opts else 0)
    tab = dpd[(dpd.cenario == sc_sel) & (dpd.pais == pa_sel)].pivot_table(index="setor", columns="ano", values="delta_pd_pp")
    tab.index = tab.index.map(lambda x: f"{SECTOR_NAME.get(x, x)} ({x})")
    bl = data["base"][(data["base"].cenario == sc_sel) & (data["base"].pais == pa_sel)].set_index("ano")["baseline_pd_pp"]
    if len(bl):
        st.caption("PD baseline do CLIMACRED (p.p.), igual para todos os setores: "
                   + "; ".join(f"{a}: {f3(v)}" for a, v in bl.items()))
    st.dataframe(tab.style.format(f3), width="stretch")
    if dpd_src == "ill":
        st.caption("Valores ilustrativos (p.p. sobre a baseline). Âncoras publicadas: "
                   + "; ".join(f"{SECTOR_NAME[s]} {y} em {c_}: {t}" for (c_, s, y), t in ANCHORS.items())
                   + ". Os demais são premissas a substituir pela série do IIASA.")
    with st.expander("Como montar o CSV a partir do NGFS Scenario Explorer"):
        st.markdown("1. Acesse https://data.ece.iiasa.ac.at/ngfs-phase-5-short-term/#/downloads e entre como convidado (*Guest login*).\n"
                    "2. Baixe o pacote de dados no fim da página e extraia `CLIMACRED_IIASA_<data>.xlsx`.\n"
                    "3. Salve o arquivo em `data/ngfs/` (carregado automaticamente e fora do git) ou envie pela barra lateral.\n\n"
                    "Variáveis usadas: `pd_adjustment|<setor>` (ΔPD em p.p.) e `baseline_pd|<setor>` (PD baseline). "
                    "Formato longo alternativo:")
        st.code("cenario,pais,setor,ano,delta_pd_pp\nHWTP,Brasil,Agriculture,2030,1.536", language="text")

with T["Metodologia"]:
    st.markdown((DATA.parent / "docs" / "metodologia.md").read_text(encoding="utf-8"))

with T["Relatório"]:
    md = report_text(out, cart_src, dpd_src)
    st.subheader("Artigo em PDF")
    st.caption("Relatório no formato de artigo, restrito às escolhas desta execução: "
               + ", ".join([" e ".join(MODEL_LABEL[m_] for m_ in models(out)),
                            "Δz" + (f" com T = {horizon:g}".replace(".", ",") if mode == "dz" and horizon > 1 else "") if mode == "dz" else "soma direta",
                            "benefícios " + ("considerados" if benefits else "desconsiderados"),
                            "pico de cada cenário" if year == "pico" else f"ano {year}"]) + ".")
    k1, k2 = st.columns(2)
    autor = k1.text_input("Autor", "Walter C. Neto")
    inst = k2.text_input("Instituição (opcional)", "")
    if st.button("Gerar artigo (PDF)", type="primary"):
        with st.spinner("Montando o artigo…"):
            try:
                st.session_state["artigo_pdf"] = build_article(out, data, cart_src, autor, inst)
            except Exception as e:  # noqa: BLE001
                st.error(f"Não foi possível gerar o PDF: {e}")
    if st.session_state.get("artigo_pdf"):
        st.download_button("Baixar artigo (PDF)", st.session_state["artigo_pdf"], "artigo_climacred.pdf", "application/pdf")
        st.caption("O PDF reflete os parâmetros do momento em que foi gerado; gere de novo após mudar entradas ou parâmetros.")
    st.divider()
    st.subheader("Resumo e exportações")
    st.markdown(md)
    d1, d2, d3 = st.columns(3)
    d1.download_button("Relatório (Markdown)", md.encode("utf-8"), "relatorio_climacred.md", "text/markdown")
    d2.download_button("Resultados completos (Excel)", to_excel(out, dpd, md), "resultados_climacred.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    d3.download_button("Resultados por contrato (CSV)", contracts_table(out).to_csv(index=False).encode("utf-8"),
                       "resultados_contratos.csv", "text/csv")
