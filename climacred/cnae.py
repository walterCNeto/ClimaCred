"""Base pública da CNAE (IBGE/CONCLA) e de-para completo CNAE → setor CLIMACRED.

Fontes aceitas:
1. data/cnae20_classes_isic4.csv: as 672 classes da CNAE 2.0 com a correspondência para a ISIC rev. 4 (IBGE,
   "Correspondência CNAE 2.0 x CIIU/ISIC rev. 4", rev. 2012). É a base padrão: toda subclasse (7 dígitos) herda a
   regra da sua classe (5 dígitos), e a ISIC é a classificação sobre a qual os setores do GEM-E3/CLIMACRED são definidos;
2. data/cnae_subclasses.csv: as subclasses da CNAE 2.3, quando geradas por scripts/atualizar_cnae.py (API do IBGE);
3. planilhas do IBGE enviadas no app (correspondência CNAE x ISIC ou estrutura detalhada das subclasses).
"""
from __future__ import annotations

import io
import json
import re
import unicodedata
import urllib.request
from pathlib import Path

import pandas as pd

from .config import SECTORS, cnae_digits, cnae_rule, sector_id

IBGE_URL = "https://servicodados.ibge.gov.br/api/v2/cnae/subclasses"
LOCAL = Path(__file__).resolve().parent.parent / "data" / "cnae_subclasses.csv"
LOCAL_CLASSES = Path(__file__).resolve().parent.parent / "data" / "cnae20_classes_isic4.csv"
COLS = ["subclasse", "subclasse_fmt", "descricao", "classe", "grupo", "divisao", "secao"]
CLS_COLS = ["classe", "classe_fmt", "descricao", "grupo", "divisao", "secao", "isic", "isic_parcial", "observacao"]

# Classes ISIC rev. 4 cujo setor difere da regra por divisão (usadas só para conferir a consistência do de-para)
ISIC_CLASS_MAP = {"0620": "Gas", "0721": "Non-ferrous metals", "0729": "Non-ferrous metals", "0910": "Crude Oil",
                  "1910": "Coal", "2420": "Non-ferrous metals",
                  "2432": "Non-ferrous metals", "2720": "Batteries", "3520": "Gas"}

_SECOES = [("A", 1, 3), ("B", 5, 9), ("C", 10, 33), ("D", 35, 35), ("E", 36, 39), ("F", 41, 43), ("G", 45, 47),
           ("H", 49, 53), ("I", 55, 56), ("J", 58, 63), ("K", 64, 66), ("L", 68, 68), ("M", 69, 75), ("N", 77, 82),
           ("O", 84, 84), ("P", 85, 85), ("Q", 86, 88), ("R", 90, 93), ("S", 94, 96), ("T", 97, 97), ("U", 99, 99)]


def secao_of(div: int) -> str:
    return next((s for s, a, b in _SECOES if a <= div <= b), "")


def fmt_subclasse(s: str) -> str:
    """0111301 → 0111-3/01."""
    return f"{s[:4]}-{s[4]}/{s[5:7]}" if len(s) == 7 else s


def _frame(rows: list[tuple[str, str]]) -> pd.DataFrame:
    df = pd.DataFrame(rows, columns=["subclasse", "descricao"]).drop_duplicates("subclasse")
    df = df[df.subclasse.str.len() == 7].copy()
    df["subclasse_fmt"] = df.subclasse.map(fmt_subclasse)
    df["classe"], df["grupo"], df["divisao"] = df.subclasse.str[:5], df.subclasse.str[:3], df.subclasse.str[:2]
    df["secao"] = df.divisao.astype(int).map(secao_of)
    df["descricao"] = df.descricao.astype(str).str.strip()
    return df.sort_values("subclasse")[COLS].reset_index(drop=True)


def parse_api(payload) -> pd.DataFrame:
    """JSON da API do IBGE: lista de subclasses com 'id' (7 dígitos) e 'descricao'."""
    data = json.loads(payload) if isinstance(payload, (bytes, str)) else payload
    if isinstance(data, dict):  # resposta embrulhada num objeto
        data = next((v for v in data.values() if isinstance(v, list)), [])
    rows = [(cnae_digits(d.get("id", "")), d.get("descricao", "")) for d in data if isinstance(d, dict)]
    return _frame(rows)


def parse_concla_excel(raw: bytes) -> pd.DataFrame:
    """Planilha de estrutura detalhada da CONCLA: procura, em cada linha, um código no formato 0000-0/00 e usa como
    descrição o texto mais longo da mesma linha."""
    x = pd.ExcelFile(io.BytesIO(raw))
    rows = []
    pat = re.compile(r"^\s*\d{4}-?\d/?\d{2}\s*$")
    for sh in x.sheet_names:
        df = pd.read_excel(x, sh, header=None, dtype=str)
        for _, r in df.iterrows():
            vals = [str(v).strip() for v in r.tolist() if isinstance(v, str) and str(v).strip()]
            code = next((v for v in vals if pat.match(v)), None)
            if code:
                texts = [v for v in vals if not re.search(r"\d{2}", v)]
                rows.append((cnae_digits(code), max(texts, key=len) if texts else ""))
    if not rows:
        raise ValueError("Nenhum código de subclasse (formato 0000-0/00) encontrado na planilha.")
    return _frame(rows)


def fetch_ibge(timeout: float = 8) -> pd.DataFrame:
    req = urllib.request.Request(IBGE_URL, headers={"User-Agent": "ClimaCred"})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (URL fixa do IBGE)
        return parse_api(r.read())


def load_public(allow_fetch: bool = True, save: bool = True) -> tuple[pd.DataFrame | None, str]:
    """Base pública de subclasses e a origem. Usa o arquivo local; se não houver, consulta a API do IBGE e grava o
    arquivo local. Devolve (None, motivo) quando nenhuma fonte está disponível."""
    if LOCAL.exists():
        df = pd.read_csv(LOCAL, dtype=str)
        return df[COLS], f"arquivo local {LOCAL.name} ({len(df)} subclasses)"
    if not allow_fetch:
        return None, "base pública não carregada"
    try:
        df = fetch_ibge()
    except Exception as e:  # noqa: BLE001
        return None, f"API do IBGE indisponível ({type(e).__name__})"
    if save:
        try:
            LOCAL.parent.mkdir(exist_ok=True)
            df.to_csv(LOCAL, index=False)
        except OSError:
            pass
    return df, f"API do IBGE ({len(df)} subclasses)"


def _norm_col(c) -> str:
    c = unicodedata.normalize("NFKD", str(c)).encode("ascii", "ignore").decode().strip().lower()
    return re.sub(r"[^a-z0-9]+", "_", c).strip("_")


_CODE_COLS = ("cnae", "subclasse", "subclasse_fmt", "classe", "classe_fmt", "classe_cnae_2_0", "codigo", "cod_cnae",
              "codigo_cnae", "cnae_subclasse", "cnae_classe", "divisao")
_SEC_COLS = ("setor_ngfs", "setor_climacred", "setor", "sector", "setor_ngfs_climacred")


def _pick(df: pd.DataFrame):
    cols = {_norm_col(c): c for c in df.columns}
    cc = next((cols[k] for k in _CODE_COLS if k in cols), None)
    cs = next((cols[k] for k in _SEC_COLS if k in cols), None)
    return cc, cs


def _frames(raw: bytes, name: str):
    if name.endswith((".xlsx", ".xls")):
        x = pd.ExcelFile(io.BytesIO(raw))
        for sh in x.sheet_names:
            full = pd.read_excel(x, sh, header=None, dtype=str)
            for h in range(min(12, len(full))):  # cabeçalho pode estar abaixo de linhas de nota
                df = full.iloc[h + 1:].copy()
                df.columns = full.iloc[h].tolist()
                yield df
    else:
        txt = raw.decode("utf-8-sig", errors="replace")
        first = txt.splitlines()[0] if txt.strip() else ""
        sep = ";" if first.count(";") > first.count(",") else ","
        yield pd.read_csv(io.StringIO(txt), sep=sep, dtype=str)


def read_overrides(src) -> dict[str, str]:
    """De-para do usuário: CSV ou planilha com uma coluna de código CNAE (cnae, subclasse ou classe; 2, 4, 5 ou 7
    dígitos, com ou sem pontuação) e uma de setor (setor_ngfs ou setor_climacred). Aceita também o de-para baixado do
    app e a aba cnae_para_setor do modelo. Linhas com setor não reconhecido são descartadas."""
    raw = src.getvalue() if hasattr(src, "getvalue") else Path(src).read_bytes()
    name = getattr(src, "name", str(src)).lower()
    best: dict[str, str] = {}
    for df in _frames(raw, name):
        cc, cs = _pick(df)
        if cc is None or cs is None:
            continue
        out = {}
        for c, s in zip(df[cc], df[cs]):
            k, v = cnae_digits(c), sector_id(s)
            if k and v and len(k) in (2, 4, 5, 7):
                out[k] = v
        if len(out) > len(best):  # na planilha com várias abas, fica a tabela mais completa
            best = out
    if best:
        return best
    try:
        parse_isic_correspondence(raw)
        raise ValueError("este arquivo é a base pública do IBGE (CNAE x ISIC), não um de-para. Envie-o no campo "
                         "'Base pública da CNAE (planilha do IBGE)'.")
    except ValueError as e:
        if "base pública" in str(e):
            raise
    raise ValueError("o de-para precisa de uma coluna de código CNAE (cnae, subclasse ou classe) e de uma coluna de "
                     "setor (setor_ngfs ou setor_climacred) com nomes de setor reconhecidos. Use o modelo da aba De-para CNAE.")


def build_depara(public: pd.DataFrame, overrides: dict | None = None) -> pd.DataFrame:
    """De-para completo subclasse → setor CLIMACRED, com a regra aplicada em cada linha."""
    r = public.subclasse.map(lambda s: cnae_rule(s, overrides))
    df = public.copy()
    df["setor_climacred"] = r.map(lambda t: t[0] or "")
    df["setor_pt"] = df.setor_climacred.map(lambda s: SECTORS.get(s, ""))
    df["regra"] = r.map(lambda t: t[1])
    df["chave_regra"] = r.map(lambda t: t[2])
    return df


def depara_template() -> bytes:
    """CSV modelo para o de-para do usuário."""
    ex = pd.DataFrame({"cnae": ["3511-5/01", "2710-4/01", "4930-2"], "setor_ngfs": ["Hydro electric", "Equipment for wind power technology", "Land transport"],
                       "observacao": ["geração exclusivamente hídrica (exemplo)", "fabricante de aerogeradores (exemplo)", "classe inteira (exemplo)"]})
    return ex.to_csv(index=False).encode("utf-8-sig")


# ---------------------------------------------------------------- correspondência CNAE 2.0 x ISIC rev. 4 (classes)
def parse_isic_correspondence(raw: bytes) -> pd.DataFrame:
    """Planilha do IBGE 'Correspondência entre a CNAE 2.0 x CIIU/ISIC rev. 4': uma linha por classe CNAE (5 dígitos),
    com as classes ISIC correspondentes, a marca de correspondência parcial (*) e as observações."""
    x = pd.ExcelFile(io.BytesIO(raw))
    df = pd.read_excel(x, x.sheet_names[0], header=None, dtype=str)
    pat = re.compile(r"^\d{2}\.\d{2}-\d$")
    rows = []
    for _, r in df.iterrows():
        v = [("" if (isinstance(t, float) or t is None) else str(t).strip()) for t in r.tolist()]
        i = next((k for k, t in enumerate(v) if pat.match(t)), None)
        if i is None:
            continue
        rest = v[i + 1:] + [""] * 6
        den, isic, flag, obs = rest[0], rest[1], rest[2], (rest[4] if len(rest) > 4 else "")
        rows.append((cnae_digits(v[i]), v[i], den, re.sub(r"\D", "", isic), flag == "*", obs))
    if not rows:
        raise ValueError("A planilha não tem classes no formato 00.00-0 (correspondência CNAE 2.0 x ISIC).")
    t = pd.DataFrame(rows, columns=["classe", "classe_fmt", "descricao", "isic", "parcial", "obs"])
    g = t.groupby(["classe", "classe_fmt"], sort=True)
    out = g.agg(descricao=("descricao", "first"),
                isic=("isic", lambda s: "; ".join(dict.fromkeys(x for x in s if x))),
                isic_parcial=("parcial", "any"),
                observacao=("obs", lambda s: " | ".join(dict.fromkeys(x for x in s if x and x.lower() != "nan")))).reset_index()
    out["grupo"], out["divisao"] = out.classe.str[:3], out.classe.str[:2]
    out["secao"] = out.divisao.astype(int).map(secao_of)
    return out[CLS_COLS]


def isic_sector(isic4: str) -> str | None:
    """Setor CLIMACRED de uma classe ISIC rev. 4 pelas mesmas regras de divisão (as divisões da CNAE 2.0 e da ISIC
    rev. 4 coincidem), com as exceções de ISIC_CLASS_MAP."""
    s = re.sub(r"\D", "", str(isic4 or ""))
    if len(s) < 2:
        return None
    if s[:4] in ISIC_CLASS_MAP:
        return ISIC_CLASS_MAP[s[:4]]
    return cnae_rule(s[:2])[0]


def load_classes() -> pd.DataFrame | None:
    if LOCAL_CLASSES.exists():
        return pd.read_csv(LOCAL_CLASSES, dtype=str, keep_default_na=False)
    return None


# Divergências esperadas entre o setor pela CNAE e pela ISIC, com a justificativa
EXPECTED = {
    "06000": "A classe CNAE reúne petróleo (ISIC 0610) e gás natural (0620); classificada como petróleo bruto.",
    "19314": "Biocombustíveis não têm classe ISIC própria (ISIC 2011, química básica); o CLIMACRED tem setor específico.",
    "19322": "Biocombustíveis não têm classe ISIC própria (ISIC 2011, química básica); o CLIMACRED tem setor específico.",
    "15408": "Classe com quatro ISIC (couro, madeira, borracha, plástico); predomina calçados, bens de consumo.",
    "20291": "A ISIC 1910 (coque) cobre só o alcatrão de hulha; o grosso da classe é química orgânica (ISIC 2011).",
}


def build_depara_classes(classes: pd.DataFrame, overrides: dict | None = None) -> pd.DataFrame:
    """De-para por classe CNAE 2.0 (vale para todas as subclasses da classe), com a conferência pela ISIC rev. 4."""
    df = classes.copy()
    r = df.classe.map(lambda c: cnae_rule(c, overrides))
    df["setor_climacred"] = r.map(lambda t: t[0] or "")
    df["setor_pt"] = df.setor_climacred.map(lambda s: SECTORS.get(s, ""))
    df["regra"] = r.map(lambda t: t[1])
    df["setor_pela_isic"] = df.isic.map(lambda s: "; ".join(dict.fromkeys(filter(None, (isic_sector(i) for i in str(s).split("; "))))))
    df["conferencia_isic"] = [
        "sem ISIC" if not i else "consistente" if set(i.split("; ")) == {c} else
        "divergência explicada" if k in EXPECTED else "verificar"
        for k, c, i in zip(df.classe, df.setor_climacred, df.setor_pela_isic)]
    df["nota"] = df.classe.map(lambda k: EXPECTED.get(k, ""))
    return df


def read_public_sheet(raw: bytes) -> tuple[str, pd.DataFrame]:
    """Identifica a planilha do IBGE enviada: ('classes', correspondência CNAE x ISIC) ou ('subclasses', estrutura)."""
    try:
        return "classes", parse_isic_correspondence(raw)
    except ValueError:
        return "subclasses", parse_concla_excel(raw)


def ensure_classes_file(raw: bytes) -> pd.DataFrame:
    df = parse_isic_correspondence(raw)
    LOCAL_CLASSES.parent.mkdir(exist_ok=True)
    df.to_csv(LOCAL_CLASSES, index=False)
    return df
