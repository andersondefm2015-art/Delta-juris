#!/usr/bin/env python3
"""Delta Juris — prepara índice separado dos Informativos do STF.
Uso: python importar_informativos_stf.py Dados_InformativosSTF.xlsx --output data/informativos-stf.json
Dependência: openpyxl. Não altera os arquivos do coletor STJ.
"""
from __future__ import annotations
import argparse
import collections
import datetime as dt
import hashlib
import json
from pathlib import Path
import re
import unicodedata
import tempfile
import os

from openpyxl import load_workbook

SOURCE = "https://www.stf.jus.br/arquivo/cms/informativoSTF/anexo/Informativo_Dados/Dados_InformativosSTF.xlsx"
PORTAL = "https://portal.stf.jus.br/textos/vertexto.asp?servico=informativostf"
REQUIRED = {"Informativo", "Classe Processo", "Número Processo", "Incidente Julgamento",
            "Data Julgamento", "Relator", "Órgão Julgador", "Situação Julgamento", "Título",
            "Tese Julgado", "Resumo", "Ramo Direito", "Matéria", "Repercussão Geral", "Tema RG", "Legislação"}
CANONICAL = {"Direito Comercial": "Direito Empresarial"}

def clean(x):
    if x is None:
        return ""
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    return str(x).strip()

def normalize(x):
    return re.sub(r"\s+", " ", "".join(c for c in unicodedata.normalize("NFD", x.lower())
                                           if unicodedata.category(c) != "Mn")).strip()

def date_value(x):
    if isinstance(x, (dt.datetime, dt.date)):
        return x.date().isoformat() if isinstance(x, dt.datetime) else x.isoformat()
    if x:
        for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
            try:
                return dt.datetime.strptime(clean(x), fmt).date().isoformat()
            except ValueError:
                pass
    return ""

def unique(items):
    return list(dict.fromkeys(v for v in items if v))

def branches(raw):
    return unique([x.strip() for x in clean(raw).split(";")]) or ["Sem classificação informada"]

def categories(raw_branch, raw_topics):
    names = branches(raw_branch)
    groups = re.split(r"\s+/\s+", clean(raw_topics))
    alltopics = unique(t.strip() for g in groups for t in g.split(";"))
    result = {}
    for i, n in enumerate(names):
        canon = CANONICAL.get(n, n)
        # Use per-branch labels only when the published grouping lines up.
        # Otherwise index under all published branches, without infering a new legal classification.
        topics = unique(t.strip() for t in groups[i].split(";")) if len(groups) == len(names) else alltopics
        arr = result.setdefault(canon, [])
        arr[:] = unique(arr + (topics or ["Assunto não informado"]))
    return result

def edition_url(edition):
    return f"https://www.stf.jus.br/arquivo/informativo/documento/informativo{edition}.htm"

def convert(path: Path):
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = book["dados"] if "dados" in book.sheetnames else book[book.sheetnames[0]]
        iterator = sheet.values
        header = [clean(v) for v in next(iterator)]
        if not REQUIRED.issubset(header):
            raise ValueError("Colunas ausentes: " + ", ".join(sorted(REQUIRED-set(header))))
        if len(header) != len(set(header)):
            raise ValueError("Cabeçalhos duplicados")
        records = {}
        nrows = 0
        for line, row in enumerate(iterator, start=2):
            if not any(v is not None for v in row):
                continue
            nrows += 1
            r = dict(zip(header, row))
            info, cls, number = [clean(r[k]) for k in ("Informativo", "Classe Processo", "Número Processo")]
            if not info.isdigit() or not cls or not number:
                raise ValueError(f"Identificação inválida na linha {line}; a base anterior não foi substituída.")
            edition = int(info)
            incident = clean(r["Incidente Julgamento"])
            day = date_value(r["Data Julgamento"])
            title = clean(r["Título"])
            proc = f"{cls} {number}" + (f" {incident}" if incident else "")
            # Same published item (edition + process + incident + date + title).
            # Different editions remain separate publication records.
            key = json.dumps([edition, normalize(cls), number, normalize(incident), day, normalize(title)], ensure_ascii=False)
            rid = "STF-INF-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
            cat = categories(r["Ramo Direito"], r["Matéria"])
            original_branches = branches(r["Ramo Direito"])
            matter = clean(r["Matéria"])
            entry = dict(
                id=rid, tribunal="STF", tipo="informativo", informativo=edition,
                processo=proc, titulo=title or proc, data_julgamento=day,
                relator=clean(r["Relator"]), orgao_julgador=clean(r["Órgão Julgador"]),
                situacao_julgamento=clean(r["Situação Julgamento"]) or "Não informada",
                status="pendente_verificacao", disciplinas=cat,
                ramos_oficiais=original_branches, materias_oficiais=[matter] if matter else [],
            )
            optional = {
                "uf": "UF", "tese_informativo": "Tese Julgado",
                "resumo_informativo": "Resumo", "legislacao": "Legislação",
                "tema_rg": "Tema RG", "repercussao_geral": "Repercussão Geral",
            }
            for k, col in optional.items():
                val = clean(r.get(col))
                if val:
                    entry[k] = val
            if rid in records:
                existing = records[rid]
                # Merge only duplicate publication rows, preserving all subject labels.
                for name, topics in cat.items():
                    existing["disciplinas"][name] = unique(existing["disciplinas"].get(name, []) + topics)
                existing["ramos_oficiais"] = unique(existing["ramos_oficiais"] + original_branches)
                existing["materias_oficiais"] = unique(existing["materias_oficiais"] + entry["materias_oficiais"])
                for k in optional:
                    if entry.get(k):
                        if existing.get(k) and existing[k] != entry[k]:
                            raise ValueError(f"Duplicata com dados incompatíveis na linha {line}: {proc}")
                        existing[k] = entry[k]
                for k in ("relator","orgao_julgador","situacao_julgamento"):
                    if existing.get(k) != entry.get(k):
                        raise ValueError(f"Duplicata com dados incompatíveis na linha {line}: {proc}")
            else:
                records[rid] = entry
        if not records:
            raise ValueError("Nenhum registro na planilha")
        rows = sorted(records.values(), key=lambda r: (r["data_julgamento"], r["informativo"], r["id"]), reverse=True)
        dates = [r["data_julgamento"] for r in rows if r["data_julgamento"]]
        counts = collections.Counter(d for r in rows for d in r["disciplinas"])
        statuses = collections.Counter(r["situacao_julgamento"] for r in rows)
        output = {
            "schema_version": 1,
            "tipo": "informativos_stf",
            "fonte": {"titulo":"Informativo STF — planilha de dados estruturados", "url":SOURCE, "portal":PORTAL},
            "total": len(rows), "linhas_origem": nrows, "duplicatas_consolidadas": nrows-len(rows),
            "verificados": 0, "situacoes": dict(statuses),
            "informativos_distintos": len({r["informativo"] for r in rows}),
            "ultimo_informativo": max(r["informativo"] for r in rows),
            "data_julgamento_inicio": min(dates) if dates else "",
            "data_julgamento_fim": max(dates) if dates else "",
            "atualizado_em": dt.datetime.now(dt.timezone.utc).isoformat(),
            "disciplinas": [{"nome": name, "total": count} for name,count in sorted(counts.items())],
            "registros": rows,
        }
        return output
    finally:
        book.close()

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("planilha", type=Path)
    p.add_argument("--output", type=Path, default=Path("data/informativos-stf.json"))
    args = p.parse_args()
    data = convert(args.planilha)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    # Do not overwrite an existing newer or larger archive from a stale spreadsheet.
    if args.output.exists():
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        if previous.get("tipo") != "informativos_stf":
            raise ValueError("Destino não é o índice dos Informativos STF")
        if previous.get("ultimo_informativo",0) > data["ultimo_informativo"] or previous.get("total",0) > data["total"]:
            raise ValueError("Planilha aparentemente antiga ou incompleta; mantido o índice anterior.")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.output.parent, delete=False) as f:
        temp_path = Path(f.name)
        json.dump(data, f, ensure_ascii=False, separators=(",",":"))
        f.write("\n")
    try:
        os.replace(temp_path,args.output)
    finally:
        temp_path.unlink(missing_ok=True)
    print(f"Linhas: {data['linhas_origem']} | Registros: {data['total']} | Duplicatas consolidadas: {data['duplicatas_consolidadas']} | Situações: {data['situacoes']}")
    print(f"Matérias: {len(data['disciplinas'])} | Último Informativo: {data['ultimo_informativo']} | Tamanho: {args.output.stat().st_size} bytes")

if __name__ == "__main__":
    main()
