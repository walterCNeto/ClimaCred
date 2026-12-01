"""Modelo de layout da base de entrada (Excel e CSV) e validação da carteira enviada."""
from __future__ import annotations

import io

import numpy as np
import pandas as pd

from .config import CLASS_MAP, DIV_MAP, SECTORS, SUBCLASS_MAP, cnae_digits, cnae_to_sector, sector_id

# coluna, obrigatoriedade, tipo, formato e unidade, descrição, exemplo
LAYOUT = [
    ("id_contrato", "Recomendada", "Texto", "Único por linha", "Identificador do contrato. Se ausente, o app numera as linhas.", "C0001"),
    ("cliente", "Opcional", "Texto", "Livre", "Nome ou código do tomador.", "Agropecuária Alfa S.A."),
    ("cnae", "Obrigatória*", "Texto", "Divisão (2 dígitos) ou classe (4 dígitos), sem pontos", "CNAE 2.0 do tomador; define o setor CLIMACRED.", "0115"),
    ("setor_ngfs", "Opcional*", "Texto", "Nome exato da aba setores_climacred", "Setor CLIMACRED informado diretamente; prevalece sobre o CNAE.", "Hydro electric"),
    ("pais", "Recomendada", "Texto", "Nome da aba paises (padrão: Brasil)", "País de risco da exposição.", "Brasil"),
    ("uf", "Opcional", "Texto", "Sigla", "UF da atividade (reservada para choque geográfico).", "MT"),
    ("rating", "Opcional", "Texto", "Escala interna", "Rating interno; usado em gráficos e relatórios.", "BB"),
    ("pd_12m", "Obrigatória", "Decimal", "Entre 0 e 1 (0.012 = 1,2%)", "PD de 12 meses. Não use percentual.", "0.012"),
    ("lgd", "Obrigatória", "Decimal", "Entre 0 e 1 (0.45 = 45%)", "Perda dado o default.", "0.45"),
    ("ead", "Obrigatória", "Número", "R$ milhões, maior ou igual a zero", "Exposição no default.", "85.4"),
    ("prazo_anos", "Recomendada", "Número", "Anos (padrão 2,5; limitado a 1–5 no ASRF)", "Prazo efetivo M.", "3"),
    ("provisao", "Opcional", "Número", "R$ milhões, maior ou igual a zero", "Provisão constituída; no estágio 3 é usada como EL best.", "0.52"),
    ("estagio", "Recomendada", "Inteiro", "1, 2 ou 3 (padrão 1)", "Estágio da Res. CMN 4.966; o estágio 3 não recebe choque de PD.", "1"),
]
COLS = [c[0] for c in LAYOUT]
EXAMPLES = [
    ["C0001", "Agropecuária Alfa S.A.", "0115", "", "Brasil", "MT", "BB", 0.012, 0.45, 85.4, 3, 0.52, 1],
    ["C0002", "Energia Rio Claro S.A.", "3511", "Hydro electric", "Brasil", "PR", "A", 0.004, 0.35, 120.0, 5, 0.17, 1],
    ["C0003", "Mineração Serra Negra S.A.", "0500", "", "Brasil", "SC", "BBB", 0.006, 0.45, 40.2, 4, 0.11, 2],
    ["C0004", "Construtora Beta Ltda.", "4120", "", "Brasil", "SP", "D", 0.35, 0.50, 12.7, 2, 4.45, 3],
]


def template_csv() -> bytes:
    """CSV com cabeçalho e linhas de exemplo (separador vírgula, decimal com ponto)."""
    return pd.DataFrame(EXAMPLES, columns=COLS).to_csv(index=False).encode("utf-8-sig")


def template_xlsx(countries: list[str] | None = None, depara: pd.DataFrame | None = None) -> bytes:
    """Planilha modelo: abas carteira (com exemplos), dicionario, setores_climacred, cnae_para_setor, paises e instrucoes."""
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    F = "Arial"
    HB, BOLD, NORM = Font(name=F, bold=True, color="FFFFFF"), Font(name=F, bold=True), Font(name=F)
    REQ, OPT = PatternFill("solid", fgColor="8B0F0A"), PatternFill("solid", fgColor="404040")
    EXF = PatternFill("solid", fgColor="F2F2F2")
    countries = sorted(countries or ["Brasil"])
    wb = Workbook()

    ins = wb.active
    ins.title = "instrucoes"
    lines = [
        ("Modelo de base de entrada – ClimaCred", BOLD),
        ("", NORM),
        ("1. Preencha a aba carteira, uma linha por contrato, mantendo os nomes das colunas.", NORM),
        ("2. Apague as quatro linhas de exemplo (em cinza) antes de enviar.", NORM),
        ("3. Colunas em vermelho são obrigatórias. Informe cnae ou setor_ngfs (ao menos um dos dois).", NORM),
        ("4. PD e LGD em decimal (0.012 = 1,2%), nunca em percentual. EAD e provisão em R$ milhões.", NORM),
        ("5. Salve como .xlsx (aba carteira na primeira posição) ou exporte a aba carteira como .csv.", NORM),
        ("6. Envie o arquivo no campo 'Carteira' da barra lateral do app. O app valida a base e aponta os problemas.", NORM),
        ("", NORM),
        ("Abas de apoio: dicionario (regras de cada coluna), setores_climacred (valores aceitos em setor_ngfs), "
         "cnae_para_setor (de-para usado pelo app) e paises (países com série no arquivo do CLIMACRED).", NORM),
    ]
    for i, (t, f) in enumerate(lines, 1):
        ins.cell(i, 1, t).font = f
    ins.column_dimensions["A"].width = 120

    ws = wb.create_sheet("carteira", 0)
    for j, (col, req, tipo, fmt, desc, ex) in enumerate(LAYOUT, 1):
        x = ws.cell(1, j, col)
        x.font, x.fill = HB, (REQ if req.startswith("Obrigatória") else OPT)
        x.alignment = Alignment(horizontal="center")
        x.comment = Comment(f"{req}. {tipo}; {fmt}. {desc}", "ClimaCred")
        ws.column_dimensions[x.column_letter].width = max(12, len(col) + 4)
    ws.column_dimensions["B"].width, ws.column_dimensions["D"].width = 28, 22
    for i, row in enumerate(EXAMPLES, 2):
        for j, v in enumerate(row, 1):
            x = ws.cell(i, j, v)
            x.font, x.fill = NORM, EXF
    for j in (8, 9):
        for i in range(2, 2 + len(EXAMPLES)):
            ws.cell(i, j).number_format = "0.0000"
    for i in range(2, 5001):  # CNAE como texto para preservar zeros à esquerda
        ws.cell(i, 3).number_format = "@"
    ws.cell(1, 1).comment = Comment("Linhas em cinza são exemplos: apague antes de enviar.", "ClimaCred")
    ws.freeze_panes = "A2"
    n = 5000
    dv_st = DataValidation(type="whole", operator="between", formula1="1", formula2="3", allow_blank=True,
                           error="Estágio deve ser 1, 2 ou 3.", showErrorMessage=True)
    dv_pd = DataValidation(type="decimal", operator="between", formula1="0", formula2="0.9999", allow_blank=False,
                           error="PD em decimal, entre 0 e 1 (0.012 = 1,2%).", showErrorMessage=True)
    dv_lgd = DataValidation(type="decimal", operator="between", formula1="0", formula2="1", allow_blank=False,
                            error="LGD em decimal, entre 0 e 1.", showErrorMessage=True)
    dv_ead = DataValidation(type="decimal", operator="greaterThanOrEqual", formula1="0", allow_blank=False,
                            error="EAD em R$ milhões, maior ou igual a zero.", showErrorMessage=True)
    dv_sec = DataValidation(type="list", formula1=f"=setores_climacred!$A$2:$A${len(SECTORS) + 1}", allow_blank=True,
                            error="Use um setor da aba setores_climacred ou deixe em branco.", showErrorMessage=True)
    dv_pais = DataValidation(type="list", formula1=f"=paises!$A$2:$A${len(countries) + 1}", allow_blank=True,
                             error="Use um país da aba paises.", showErrorMessage=True, errorStyle="warning")
    for dv, col in [(dv_st, "M"), (dv_pd, "H"), (dv_lgd, "I"), (dv_ead, "J"), (dv_sec, "D"), (dv_pais, "E")]:
        ws.add_data_validation(dv)
        dv.add(f"{col}2:{col}{n}")

    wd = wb.create_sheet("dicionario", 1)
    for j, h in enumerate(["Coluna", "Obrigatoriedade", "Tipo", "Formato e unidade", "Descrição", "Exemplo"], 1):
        x = wd.cell(1, j, h)
        x.font, x.fill = HB, OPT
    for i, row in enumerate(LAYOUT, 2):
        for j, v in enumerate(row, 1):
            wd.cell(i, j, v).font = BOLD if j == 1 else NORM
    wd.cell(len(LAYOUT) + 3, 1, "* Informe cnae ou setor_ngfs; se os dois vierem, setor_ngfs prevalece.").font = NORM
    for col, w in zip("ABCDEF", (14, 16, 10, 40, 70, 24)):
        wd.column_dimensions[col].width = w

    wsec = wb.create_sheet("setores_climacred")
    for j, h in enumerate(["setor_ngfs (valor aceito)", "Nome em português"], 1):
        x = wsec.cell(1, j, h)
        x.font, x.fill = HB, OPT
    for i, (k, v) in enumerate(sorted(SECTORS.items()), 2):
        wsec.cell(i, 1, k).font, wsec.cell(i, 2, v).font = NORM, NORM
    wsec.column_dimensions["A"].width, wsec.column_dimensions["B"].width = 40, 50

    wc = wb.create_sheet("cnae_para_setor")
    if depara is not None and len(depara) and "classe_fmt" in depara:
        hdr = ["Classe CNAE 2.0", "Descrição (IBGE)", "Seção", "ISIC rev. 4", "Setor CLIMACRED", "Nome em português", "Regra",
               "Conferência pela ISIC"]
        rows = depara[["classe_fmt", "descricao", "secao", "isic", "setor_climacred", "setor_pt", "regra",
                       "conferencia_isic"]].values.tolist()
        note = ("De-para por classe da CNAE 2.0 (IBGE, correspondência CNAE 2.0 x ISIC rev. 4). Toda subclasse (7 dígitos) "
                "segue a classe a que pertence (5 primeiros dígitos). CNAE sem correspondência não recebe choque, salvo se "
                "setor_ngfs for informado.")
        widths = (14, 70, 7, 22, 34, 40, 18, 22)
    elif depara is not None and len(depara):
        hdr = ["Subclasse", "Descrição (IBGE)", "Classe", "Divisão", "Seção", "Setor CLIMACRED", "Nome em português", "Regra"]
        rows = depara[["subclasse_fmt", "descricao", "classe", "divisao", "secao", "setor_climacred", "setor_pt", "regra"]].values.tolist()
        note = ("De-para completo da CNAE 2.3 Subclasses (base pública do IBGE). A coluna Regra indica o nível usado: subclasse, "
                "classe, divisão ou padrão (serviços). CNAE sem correspondência não recebe choque, salvo se setor_ngfs for informado.")
        widths = (12, 70, 9, 9, 7, 34, 40, 18)
    else:
        hdr = ["CNAE", "Nível", "Setor CLIMACRED", "Nome em português"]
        rows = [(k, "subclasse (7 dígitos)", v, SECTORS.get(v, "")) for k, v in sorted(SUBCLASS_MAP.items())]
        rows += [(k, "classe (4 dígitos)", v, SECTORS.get(v, "")) for k, v in sorted(CLASS_MAP.items())]
        rows += [(f"{d:02d}", "divisão (2 dígitos)", v, SECTORS.get(v, "")) for d, v in sorted(DIV_MAP.items())]
        rows += [("36 a 99 (demais)", "divisão (2 dígitos)", "Market Services", SECTORS["Market Services"])]
        note = ("Precedência: subclasse, classe e divisão. CNAE sem correspondência não recebe choque, salvo se setor_ngfs "
                "for informado. Carregue a base pública do IBGE no app para obter o de-para completo por subclasse.")
        widths = (18, 22, 40, 50)
    for j, h in enumerate(hdr, 1):
        x = wc.cell(1, j, h)
        x.font, x.fill = HB, OPT
    for i, row in enumerate(rows, 2):
        for j, v in enumerate(row, 1):
            wc.cell(i, j, v).font = NORM
    wc.cell(len(rows) + 3, 1, note).font = NORM
    for col, w in zip("ABCDEFGH", widths):
        wc.column_dimensions[col].width = w
    wc.freeze_panes = "A2"

    wp = wb.create_sheet("paises")
    x = wp.cell(1, 1, "pais (valor aceito)")
    x.font, x.fill = HB, OPT
    for i, c in enumerate(countries, 2):
        wp.cell(i, 1, c).font = NORM
    wp.cell(len(countries) + 3, 1, "Países sem série usam a série do país padrão escolhido no app (em geral, Brasil).").font = NORM
    wp.column_dimensions["A"].width = 40

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _num(s: pd.Series) -> pd.Series:
    t = s.astype(str).str.strip().str.replace("%", "", regex=False)
    t = t.where(~t.str.contains(",") | t.str.contains(r"\.\d+,"), t.str.replace(".", "", regex=False).str.replace(",", ".", regex=False))
    return pd.to_numeric(t.str.replace(",", "", regex=False), errors="coerce")


def _n(k: int, sing: str, plur: str) -> str:
    return f"{k} {sing if k == 1 else plur}"


def validate(raw: pd.DataFrame, countries: list[str] | None = None, overrides: dict | None = None,
             public: pd.DataFrame | None = None, classes: pd.DataFrame | None = None) -> list[tuple[str, str]]:
    """Confere a base enviada contra o layout. Devolve [(nível, mensagem)], nível em {'erro', 'aviso', 'ok'}."""
    out: list[tuple[str, str]] = []
    cols = {str(c).strip(): c for c in raw.columns}
    ren = {"id": "id_contrato", "pd": "pd_12m", "prazo": "prazo_anos", "prov": "provisao"}
    for k, v in ren.items():
        if k in cols and v not in cols:
            cols[v] = cols.pop(k)
    n = len(raw)
    miss = [c for c in ("pd_12m", "lgd", "ead") if c not in cols]
    if miss:
        out.append(("erro", f"Colunas obrigatórias ausentes: {', '.join(miss)}."))
    if "cnae" not in cols and "setor_ngfs" not in cols:
        out.append(("erro", "Informe a coluna cnae ou a coluna setor_ngfs; sem elas não há como atribuir o setor."))
    extra = [c for c in cols if c not in COLS]
    if extra:
        out.append(("aviso", f"Colunas fora do layout, mantidas na exportação e ignoradas no cálculo: {', '.join(map(str, extra[:8]))}."))
    if n == 0:
        out.append(("erro", "A base não tem linhas."))
        return out
    g = lambda c: raw[cols[c]] if c in cols else pd.Series([np.nan] * n, dtype=object)  # noqa: E731
    if "pd_12m" in cols:
        pdv = _num(g("pd_12m"))
        k = int((pdv >= 1).sum())
        if k:
            out.append(("erro", f"{_n(k, 'linha', 'linhas')} com pd_12m ≥ 1. A PD deve estar em decimal (0.012 = 1,2%), não em percentual; "
                                "essas linhas são ignoradas."))
        k = int(pdv.isna().sum() + (pdv < 0).sum())
        if k:
            out.append(("erro", f"{_n(k, 'linha', 'linhas')} com pd_12m vazia, não numérica ou negativa; essas linhas são ignoradas."))
    if "lgd" in cols:
        lg = _num(g("lgd"))
        k = int(((lg > 1) | (lg < 0) | lg.isna()).sum())
        if k:
            out.append(("erro", f"{_n(k, 'linha', 'linhas')} com lgd fora de 0 a 1 ou vazia (use 0.45 para 45%); essas linhas são ignoradas."))
    if "ead" in cols:
        e = _num(g("ead"))
        k = int(((e < 0) | e.isna()).sum())
        if k:
            out.append(("erro", f"{_n(k, 'linha', 'linhas')} com ead negativa ou vazia; essas linhas são ignoradas."))
        if e.median(skipna=True) > 50_000:
            out.append(("aviso", "A EAD mediana passa de R$ 50 bi por contrato. Confirme se a base está em R$ milhões, e não em reais."))
    if "id_contrato" in cols:
        d = int(g("id_contrato").astype(str).duplicated().sum())
        if d:
            out.append(("aviso", f"{_n(d, 'identificador de contrato repetido', 'identificadores de contrato repetidos')}."))
    else:
        out.append(("aviso", "Sem id_contrato: o app numera as linhas, o que dificulta cruzar a exportação com a base original."))
    sec_in = g("setor_ngfs").fillna("").astype(str).str.strip()
    bad_sec = sorted({s for s in sec_in if s and s.lower() != "nan" and sector_id(s) is None})
    if bad_sec:
        out.append(("aviso", f"Valores de setor_ngfs não reconhecidos (usa-se o CNAE): {', '.join(bad_sec[:6])}. "
                             "Consulte a aba setores_climacred do modelo."))
    cn = g("cnae").fillna("").astype(str).str.replace(r"\.0$", "", regex=True).str.replace(r"\D", "", regex=True)
    cn = cn.where(cn.str.len() != 1, cn.str.zfill(2))
    cn = cn.where(~cn.str.len().isin([3, 6]), cn.map(lambda v: v.zfill(len(v) + 1)))
    has_sec = sec_in.map(lambda s: sector_id(s) is not None) | cn.map(lambda c: cnae_to_sector(c, overrides) is not None)
    if classes is not None and len(classes):
        k5, k4 = set(classes.classe), set(classes.classe.str[:4])
        unk = sorted({c for c in cn if (len(c) >= 5 and c[:5] not in k5) or (len(c) == 4 and c not in k4)})
        if unk:
            out.append(("aviso", f"{_n(len(unk), 'código CNAE sem classe correspondente', 'códigos CNAE sem classe correspondente')} "
                                 f"na CNAE 2.0 do IBGE (usa-se a divisão): {', '.join(unk[:6])}."))
    if public is not None and len(public):
        known = set(public.subclasse)
        sub = cn[cn.str.len() >= 7].str[:7]
        unk = sorted(set(sub) - known)
        if unk:
            out.append(("aviso", f"{_n(len(unk), 'subclasse CNAE inexistente', 'subclasses CNAE inexistentes')} na CNAE 2.3 do IBGE "
                                 f"(usa-se a divisão): {', '.join(unk[:6])}."))
    k = int((~has_sec).sum())
    if k:
        ex = sorted({c for c in cn[~has_sec] if c})[:6]
        out.append(("aviso", f"{_n(k, 'contrato', 'contratos')} sem setor CLIMACRED (CNAE sem correspondência e sem setor_ngfs), que não recebem choque"
                             + (f"; CNAEs: {', '.join(ex)}." if ex else ".")))
    if "estagio" in cols:
        st_ = pd.to_numeric(g("estagio"), errors="coerce")
        k = int((st_.notna() & ~st_.isin([1, 2, 3])).sum())
        if k:
            out.append(("aviso", f"{_n(k, 'linha', 'linhas')} com estagio diferente de 1, 2 ou 3; tratadas como estágio 1."))
    else:
        out.append(("aviso", "Sem a coluna estagio: todos os contratos são tratados como estágio 1."))
    if "prazo_anos" not in cols:
        out.append(("aviso", "Sem a coluna prazo_anos: usa-se o prazo efetivo de 2,5 anos."))
    if countries:
        p = g("pais").fillna("Brasil").astype(str).str.strip().replace({"": "Brasil", "nan": "Brasil"})
        sem = sorted(set(p) - set(countries))
        if sem:
            out.append(("aviso", f"Países sem série no arquivo do CLIMACRED, que usam a série do país padrão: {', '.join(sem[:6])}."))
    if not any(lv == "erro" for lv, _ in out):
        out.insert(0, ("ok", f"Layout reconhecido: {n} linhas."))
    return out
