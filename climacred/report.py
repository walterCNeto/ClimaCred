"""Formatação, relatório em texto e exportação para Excel."""
from __future__ import annotations

import io

import pandas as pd

from .config import SECTOR_NAME, YEARS


REF_TXT = {"ngfs": "PD baseline do CLIMACRED", "ngfs+cart": "PD baseline do CLIMACRED (média da carteira onde não há série)", "cart": "PD média da carteira no setor", "fix": "PD de referência informada"}


def f3(x) -> str:
    """Número no padrão brasileiro com três casas decimais."""
    if x is None or pd.isna(x):
        return "–"
    x = 0.0 if abs(x) < 5e-4 else float(x)
    return f"{x:,.3f}".replace(",", "X").replace(".", ",").replace("X", ".")


def f2(x) -> str:
    if x is None or pd.isna(x):
        return "–"
    x = 0.0 if abs(x) < 5e-3 else float(x)
    return f"{x:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def money(x_mi) -> str:
    """Valor em R$ milhões -> 'R$ 1,23 bi' ou 'R$ 45,67 mi' (duas casas)."""
    if x_mi is None or pd.isna(x_mi):
        return "–"
    return f"R$ {f2(x_mi / 1000)} bi" if abs(x_mi) >= 1000 else f"R$ {f2(x_mi)} mi"


def unit_for(values) -> tuple[float, str, str]:
    """Escala comum para uma tabela/gráfico: (divisor, 'bilhões'/'milhões', 'bi'/'mi')."""
    v = [abs(float(x)) for x in values if x is not None and not pd.isna(x)]
    return (1000.0, "bilhões", "bi") if v and max(v) >= 1000 else (1.0, "milhões", "mi")


def pc2(x) -> str:
    return "–" if x is None or pd.isna(x) else f2(100 * x) + "%"


def has_pr(pr) -> bool:
    return pr is not None and not pd.isna(pr) and pr > 0


def impact(x_mi, pr, longo: bool = False) -> str:
    """'19,43% do PR' quando o PR foi informado; senão o valor em R$."""
    if has_pr(pr):
        return f"{pc2(x_mi / pr)} do {'Patrimônio de Referência' if longo else 'PR'}"
    return money(x_mi)


def pc(x) -> str:
    return "–" if x is None or pd.isna(x) else f3(100 * x) + "%"


def scenario_table(out: dict) -> pd.DataFrame:
    b, pr = out["base"], out["params"].pr
    nan = float("nan")
    rows = [{"Cenário": "Base", "Ano": "–", "PD média": b["pdw"], "Perda esperada": b["pe"], "Δ PE": nan,
             "Capital ASRF": b["cap"], "Δ capital": nan, "Δ PE líquida de provisão": nan, "Acréscimo": nan, "Benefício": nan, "Impacto líquido": nan, "Impacto líquido % PR": nan,
             "EAD com ΔPD": nan}]
    for r in out["results"]:
        e = r["ev"]
        rows.append({"Cenário": r["sc"]["nome"], "Ano": str(YEARS[r["yi"]]), "PD média": e["pd_media"],
                     "Perda esperada": e["pe"], "Δ PE": e["dpe"], "Capital ASRF": e["cap"], "Δ capital": e["dcap"],
                     "Δ PE líquida de provisão": e["exc"] - b["exc"], "Acréscimo": e.get("acr", e["dtot"]),
                     "Benefício": e.get("ben", 0.0), "Impacto líquido": e["dtot"],
                     "Impacto líquido % PR": e["dtot"] / pr if has_pr(pr) else nan,
                     "EAD com ΔPD": e["cobertura"]})
    df = pd.DataFrame(rows)
    drop = []
    if not has_asrf(out):
        drop += ["Capital ASRF", "Δ capital", "Acréscimo", "Benefício", "Impacto líquido", "Impacto líquido % PR"]
    elif not has_benefits(out):
        drop += ["Acréscimo", "Benefício"]
    if not has_pr(pr):
        drop += ["Impacto líquido % PR"]
    return df.drop(columns=[c for c in dict.fromkeys(drop) if c in df])


def sector_table(out: dict) -> pd.DataFrame:
    c = out["portfolio"]
    t = c.assign(setor=c["sec"].map(SECTOR_NAME).fillna("Sem mapeamento")).groupby("setor")["ead"].sum().rename("EAD").to_frame()
    for r in out["results"]:
        per = r["per"].assign(setor=r["per"]["setor"].map(SECTOR_NAME).fillna("Sem mapeamento"))
        t[r["sc"]["curto"]] = per.groupby("setor")["delta_pe"].sum()
    cols = [r["sc"]["curto"] for r in out["results"]]
    t = t.fillna(0)
    return t.loc[t[cols].max(axis=1).sort_values(ascending=False).index]


def worst(out: dict) -> dict:
    return max(out["results"], key=lambda r: r["ev"]["dtot"])


MODEL_LABEL = {"asrf": "ASRF (IRB)", "crp": "CreditRisk+"}


def models(out: dict) -> tuple:
    """Modelos de capital escolhidos na execução: ('asrf',), ('crp',) ou ('asrf', 'crp')."""
    m = out.get("models")
    if not m:
        m = ("asrf", "crp") if out.get("crp") else ("asrf",)
    return tuple(x for x in ("asrf", "crp") if x in m and (x != "crp" or out.get("crp")))


def has_asrf(out: dict) -> bool:
    return "asrf" in models(out)


def has_crp(out: dict) -> bool:
    return "crp" in models(out)


def has_benefits(out: dict) -> bool:
    """Há benefício (ΔPD negativa reduzindo perda) em algum cenário, pelos modelos escolhidos."""
    if not getattr(out["params"], "benefits", True):
        return False
    return any(model_delta(out, r, m)["ben"] < -1e-9 for r in out["results"] for m in models(out))


def cap_model(out: dict) -> str:
    ms = models(out)
    if len(ms) == 1:
        return ms[0]
    return "crp" if out.get("cap_model") == "crp" else "asrf"


def model_delta(out: dict, r: dict, model: str | None = None) -> dict:
    """Variação de PE, PI e total (PE + PI) de um cenário pelo modelo de capital escolhido."""
    model = model or cap_model(out)
    if model == "crp":
        x, b = out["crp"]["cen"][r["sc"]["id"]], out["crp"]["base"]
        acr = x.get("cea_acr", x["cea"]) - b["cea"]
        dt = x["cea"] - b["cea"]
        return {"dpe": x["pe"] - b["pe"], "dpi": x["pi"] - b["pi"], "dtot": dt, "tot": x["cea"], "pi": x["pi"],
                "acr": acr, "ben": dt - acr}
    e, b = r["ev"], out["base"]
    return {"dpe": e["dpe"], "dpi": e["dcap"], "dtot": e["dtot"], "tot": e["pe"] + e["cap"], "pi": e["cap"],
            "acr": e.get("acr", e["dtot"]), "ben": e.get("ben", 0.0)}


def model_base(out: dict, model: str | None = None) -> dict:
    model = model or cap_model(out)
    if model == "crp":
        b = out["crp"]["base"]
        return {"pe": b["pe"], "pi": b["pi"], "tot": b["cea"]}
    b = out["base"]
    return {"pe": b["pe"], "pi": b["cap"], "tot": b["pe"] + b["cap"]}


def worst_model(out: dict, model: str | None = None) -> dict:
    return max(out["results"], key=lambda r: model_delta(out, r, model)["dtot"])


def capital_compare(out: dict) -> pd.DataFrame:
    """PE, perda inesperada e total pelos dois modelos, na base e em cada cenário (R$ mi)."""
    rows = []
    has_crp = bool(out.get("crp"))
    ben = has_benefits(out)
    def row(nome, ano, a, c):  # noqa: E306
        d = {"Cenário": nome, "Ano": ano, "PE": a["pe"], "PI ASRF (K·EAD)": a["pi"], "CEA ASRF (PE + K·EAD)": a["tot"]}
        if has_crp:
            d.update({"PI CreditRisk+": c["pi"], "CEA CreditRisk+": c["tot"]})
        return d
    rows.append(row("Base", "–", model_base(out, "asrf"), model_base(out, "crp") if has_crp else None))
    for r in out["results"]:
        a = model_delta(out, r, "asrf")
        c = model_delta(out, r, "crp") if has_crp else None
        d = row(r["sc"]["nome"], str(YEARS[r["yi"]]), {"pe": r["ev"]["pe"], "pi": a["pi"], "tot": a["tot"]},
                {"pi": c["pi"], "tot": c["tot"]} if has_crp else None)
        if ben:
            d["Acréscimo ASRF"], d["Benefício ASRF"] = a["acr"], a["ben"]
        d["Δ CEA ASRF"] = a["dtot"]
        if has_crp:
            if ben:
                d["Acréscimo CreditRisk+"], d["Benefício CreditRisk+"] = c["acr"], c["ben"]
            d["Δ CEA CreditRisk+"] = c["dtot"]
        rows.append(d)
    return pd.DataFrame(rows)


def report_text(out: dict, cart_src: str, dpd_src: str) -> str:
    p, b, R = out["params"], out["base"], out["results"]
    mdl = cap_model(out)
    lab = MODEL_LABEL[mdl]
    other = "crp" if mdl == "asrf" else "asrf"
    w = worst_model(out)
    dw = model_delta(out, w)
    main = [r for r in R if r["ev"]["cobertura"] >= 0.5] or R
    best = min(main, key=lambda r: model_delta(out, r)["dtot"])
    mb = model_base(out)
    c = out["portfolio"]
    nm = c.loc[c["sec"].isna(), "ead"].sum()
    par = [
        f"Escopo. Carteira PJ com {len(c)} contratos e EAD de {money(b['ead'])}"
        f"{' (carteira de exemplo, fictícia)' if cart_src == 'ex' else ''}. "
        + (f"Patrimônio de Referência considerado: {money(p.pr)}." if has_pr(p.pr) else "Patrimônio de Referência não informado; impactos em R$."),
        f"Cenários. {len(R)} cenários de curto prazo do NGFS (2024–2030), com ΔPD por setor "
        f"{'ilustrativa, ancorada em valores publicados e premissas para os demais setores' if dpd_src == 'ill' else 'do modelo CLIMACRED (NGFS Phase 5 Short-Term, IIASA)'}. "
        f"A ΔPD foi aplicada {'por deslocamento Δz a partir da ' + REF_TXT.get(R[0].get('ref_used'), 'PD de referência') if p.mode == 'dz' else 'por soma direta em pontos percentuais'}; "
        f"ano de avaliação: {'pico de cada cenário' if p.year == 'pico' else p.year}.",
        f"Capital de referência: {lab}. Na base, CEA = PE + PI = {money(mb['pe'])} + {money(mb['pi'])} = {money(mb['tot'])}.",
        f"Resultado. O cenário mais severo é {w['sc']['nome']} ({YEARS[w['yi']]}): perda esperada +{money(dw['dpe'])}, "
        f"perda inesperada +{money(dw['dpi'])}, total de {impact(dw['dtot'], p.pr)}. O mais brando é "
        f"{best['sc']['nome']}, com {impact(model_delta(out, best)['dtot'], p.pr)}. Líquida das provisões constituídas, a perda "
        f"esperada incremental no pior cenário é de {money(w['ev']['exc'] - b['exc'])}.",
    ]
    if len(models(out)) == 2:
        do = model_delta(out, w, other)
        par.append(f"Comparação de modelos. No mesmo cenário, pelo {MODEL_LABEL[other]} o aumento do capital total seria de "
                   f"{impact(do['dtot'], p.pr)} (perda inesperada +{money(do['dpi'])}). O ASRF mede o capital contrato a contrato "
                   "com correlação regulatória e ajuste de prazo; o CreditRisk+ mede a carteira inteira e capta concentração.")
    if p.mode == "dz" and p.horizon > 1:
        par.append(f"Horizonte. O Δz foi medido entre PDs anualizadas, com T = {f2(p.horizon)} anos para a baseline_pd do CLIMACRED.")
    par.append("Benefícios. " + ("ΔPD negativas mantidas; o impacto é líquido de benefícios setoriais." if p.benefits else
                                 "ΔPD negativas zeradas; o impacto corresponde apenas ao acréscimo."))
    if out["base"].get("n_def"):
        par.append(f"Estágio 3. {out['base']['n_def']} contratos ({money(out['base']['ead_def'])} de EAD) já inadimplidos, sem choque de PD.")
    par += [
        f"Cobertura e limites. {'R$ ' + f3(nm) + ' mi de EAD sem setor mapeado ficaram sem choque. ' if nm > 0 else ''}"
        "Balanço estático, LGD constante, sem geografia intra-país e sem mitigadores (seguro rural, Proagro, garantias públicas); "
        "o CLIMACRED não considera garantias governamentais nem programas de apoio.",
    ]
    tab = f"| Cenário | Ano | Δ PE | Δ PI ({lab}) | Δ total |\n|---|---|---:|---:|---:|\n" + "\n".join(
        f"| {r['sc']['nome']} | {YEARS[r['yi']]} | {money(model_delta(out, r)['dpe'])} | {money(model_delta(out, r)['dpi'])} | "
        f"{impact(model_delta(out, r)['dtot'], p.pr)} |" for r in R)
    return "# Relatório de impacto – estresse climático (NGFS curto prazo / CLIMACRED)\n\n" + "\n\n".join(par) + "\n\n" + tab + "\n"


def contracts_table(out: dict) -> pd.DataFrame:
    """Resultados por contrato com as colunas das escolhas da execução."""
    df = pd.concat([r["per"] for r in out["results"]], ignore_index=True)
    drop = []
    if not has_asrf(out):
        drop.append("delta_capital")
    if not getattr(out["params"], "benefits", True) or not has_benefits(out):
        drop.append("pd_acrescimo")
    if out["params"].mode != "dz":
        drop.append("pd_ref")
    return df.drop(columns=[c for c in drop if c in df])


def to_excel(out: dict, dpd: pd.DataFrame, report_md: str) -> bytes:
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        pd.DataFrame({"Relatório": report_md.splitlines()}).to_excel(xw, sheet_name="Relatorio", index=False)
        scenario_table(out).to_excel(xw, sheet_name="Cenarios", index=False)
        y = out["yearly"]
        y = y[y.modo == out["params"].mode].drop(columns=["modo"])
        if not has_asrf(out):
            y = y.drop(columns=[k for k in ("cap", "dcap", "dtot") if k in y])
        y.to_excel(xw, sheet_name="Trajetoria", index=False)
        sector_table(out).to_excel(xw, sheet_name="Setores")
        contracts_table(out).to_excel(xw, sheet_name="Contratos", index=False)
        dpd.to_excel(xw, sheet_name="DeltaPD", index=False)
        if len(models(out)) == 2:
            capital_compare(out).to_excel(xw, sheet_name="Capital_ASRF_x_CRplus", index=False)
        if has_crp(out):
            crp = out["crp"]
            rows = [{"cenario": "Base", "pe": crp["base"]["pe"], "pi": crp["base"]["pi"], "cea": crp["base"]["cea"],
                     "quantil": crp["base"]["quantil"]}]
            rows += [{"cenario": k, "pe": v["pe"], "pi": v["pi"], "cea": v["cea"], "quantil": v["quantil"]} for k, v in crp["cen"].items()]
            pd.DataFrame(rows).to_excel(xw, sheet_name="CreditRiskPlus", index=False)
            crp["base"]["fatores"].to_excel(xw, sheet_name="CRPlus_fatores_base", index=False)
        out["portfolio"].drop(columns=[k for k in ("capb", "peb", "k_def") if k in out["portfolio"]]
                              if not has_asrf(out) else ["capb", "peb"]).to_excel(xw, sheet_name="Carteira", index=False)
    return buf.getvalue()


# ---------------------------------------------------------------- base de saída com o choque aplicado
OUTPUT_COLS = ["cenario_id", "cenario", "ano", "setor_climacred", "estagio_usado", "metodo", "horizonte_T", "beneficios",
               "pd_ref", "delta_pd_pp", "delta_z", "choque_aplicado", "pd_original", "pd_stress"]


def shocked_base(out: dict, scen_ids: list | None = None, include_base: bool = True) -> pd.DataFrame:
    """Base de contratos com o choque aplicado, em formato longo (uma linha por contrato e cenário).

    Mantém todas as colunas da base de entrada e acrescenta a PD original (pd_12m informada), a PD estressada
    (pd_stress) e os insumos do choque. Contratos sem choque (estágio 3 ou sem série para o país/setor) têm
    pd_stress = pd_original. Com include_base, o cenário BASE repete a carteira sem choque."""
    import numpy as np
    from scipy.stats import norm

    p, c = out["params"], out["portfolio"]
    inp = out.get("input")
    if inp is None:
        inp = c.drop(columns=[k for k in ("sec", "default", "pdb", "m", "el_def", "k_def", "capb", "peb") if k in c])
    inp = inp.reset_index(drop=True)
    pd0 = pd.to_numeric(inp["pd_12m"], errors="coerce").to_numpy(float)
    common = {"setor_climacred": c["sec"].map(lambda s: SECTOR_NAME.get(s, "") if isinstance(s, str) else "").to_numpy(),
              "estagio_usado": c["estagio"].to_numpy(), "metodo": "Δz" if p.mode == "dz" else "soma direta",
              "horizonte_T": float(p.horizon), "beneficios": "sim" if p.benefits else "não"}
    frames = []
    if include_base:
        frames.append(inp.assign(cenario_id="BASE", cenario="Base (sem choque)", ano="", **common, pd_ref=np.nan,
                                 delta_pd_pp=np.nan, delta_z=np.nan, choque_aplicado=False, pd_original=pd0, pd_stress=pd0))
    for r in out["results"]:
        sid = r["sc"]["id"]
        if scen_ids is not None and sid not in scen_ids:
            continue
        per = r["per"].reset_index(drop=True)
        d = per["delta_pd_pp"].to_numpy(float)
        ok = ~np.isnan(d) & ~c["default"].to_numpy(bool)
        pb, ps = per["pd_base"].to_numpy(float), per["pd_estressada"].to_numpy(float)
        dz = norm.ppf(np.clip(ps, 1e-12, 1 - 1e-12)) - norm.ppf(np.clip(pb, 1e-12, 1 - 1e-12))
        dz = np.where(ok, np.where(np.abs(dz) < 1e-10, 0.0, dz), np.nan)
        frames.append(inp.assign(cenario_id=sid, cenario=r["sc"]["nome"], ano=str(YEARS[r["yi"]]), **common,
                                 pd_ref=np.where(ok, per["pd_ref"].to_numpy(float), np.nan),
                                 delta_pd_pp=np.where(ok, d, np.nan),
                                 delta_z=dz if p.mode == "dz" else np.nan,
                                 choque_aplicado=ok, pd_original=pd0, pd_stress=np.where(ok, ps, pd0)))
    df = pd.concat(frames, ignore_index=True)
    orig = [k for k in inp.columns if k not in OUTPUT_COLS]
    return df[orig + OUTPUT_COLS]


def to_csv_bytes(df: pd.DataFrame, br: bool = True) -> bytes:
    """CSV em UTF-8 com BOM. br=True: separador ';' e vírgula decimal (Excel em português); br=False: ',' e ponto."""
    return df.to_csv(index=False, sep=";" if br else ",", decimal="," if br else ".",
                     float_format="%.10g").encode("utf-8-sig")
