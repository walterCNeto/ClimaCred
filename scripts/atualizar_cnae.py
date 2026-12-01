"""Baixa a CNAE 2.3 Subclasses da API do IBGE e grava data/cnae_subclasses.csv (base pública usada no de-para).

Uso: python scripts/atualizar_cnae.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from climacred.cnae import LOCAL, build_depara, fetch_ibge  # noqa: E402

df = fetch_ibge()
LOCAL.parent.mkdir(exist_ok=True)
df.to_csv(LOCAL, index=False)
dp = build_depara(df)
print(f"{len(df)} subclasses gravadas em {LOCAL}")
print(dp.regra.value_counts().to_string())
