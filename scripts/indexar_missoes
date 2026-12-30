"""Indexa correspondências temáticas em acórdãos já existentes no Delta Juris.
Usa a ementa oficial em memória; publica apenas chaves de termos e IDs.
Não modifica o banco original nem declara teses ou julgados verificados.
"""
from __future__ import annotations
import argparse
import collections
import datetime as dt
import hashlib
import json
import os
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 1
BANK = ROOT / "data" / "jurisprudencia"
TAX = ROOT / "data" / "missao-taxonomia.json"
OUTPUT = ROOT / "data" / "missoes-juris"
END = ""

def fold(value):
    plain = unicodedata.normalize("NFD", str(value or "").lower())
    plain = "".join(c for c in plain if unicodedata.category(c) != "Mn")
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()

def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))

def put(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    os.replace(tmp, path)

def validate_tax(raw):
    if raw.get("schema_version") != SCHEMA or not isinstance(raw.get("disciplinas"), dict):
        raise ValueError("Taxonomia incompatível")
    for slug, topics in raw["disciplinas"].items():
        if not re.fullmatch(r"[a-z0-9_]+", slug) or not isinstance(topics, dict):
            raise ValueError("Disciplina inválida")
        for key, info in topics.items():
            if key != fold(key) or not key or not isinstance(info.get("label"), str) or not isinstance(info.get("terms"), list):
                raise ValueError("Tópico inválido")
            if any(not isinstance(term, str) or not term or fold(term) != term for term in info["terms"]):
                raise ValueError("Termo inválido")
    return raw["disciplinas"]

def make_trie(terms):
    trie = {}
    for term in terms:
        node = trie
        for word in term.split():
            node = node.setdefault(word, {})
        node[END] = term
    return trie

def find_terms(text, trie):
    words = fold(text).split()
    found = set()
    for i in range(len(words)):
        node = trie
        for j in range(i, len(words)):
            node = node.get(words[j])
            if node is None:
                break
            if END in node:
                found.add(node[END])
    return sorted(found)

def source_signature(items, taxonomy_hash):
    return digest([taxonomy_hash, sorted((r["id"], r.get("disciplina_id"), r.get("fonte", {}).get("id_original"), r.get("fonte", {}).get("data_extracao")) for r in items)])

def index_records(records, tax, read_source, cache=None, official=lambda _: True):
    """read_source recebe a URL do arquivo oficial. Não faz novas classificações."""
    tax_hash = digest(tax)
    tries = {slug: make_trie({term for info in topics.values() for term in info["terms"]}) for slug, topics in tax.items()}
    groups = collections.defaultdict(list)
    # Matérias sem taxonomia não são confundidas com matérias cobertas.
    for r in records.values():
        if r.get("disciplina_id") not in tries:
            continue
        url = (r.get("fonte") or {}).get("arquivo_json")
        if isinstance(url, str) and official(url):
            groups[url].append(r)
    old = cache.get("sources", {}) if isinstance(cache, dict) and cache.get("schema_version") == SCHEMA and cache.get("taxonomy_hash") == tax_hash else {}
    sources, errors, indexed = {}, [], {}
    for url, items in sorted(groups.items()):
        signature = source_signature(items, tax_hash)
        saved = old.get(url, {})
        allowed = {r["id"]: r for r in items}
        hits = saved.get("hits", {}) if saved.get("signature") == signature else {}
        if not isinstance(hits, dict):
            hits = {}
        hits = {i: t for i, t in hits.items() if i in allowed and isinstance(t,list)}
        if len(hits) != len(items):
            try:
                raw = read_source(url)
                if not isinstance(raw, list):
                    raise ValueError("Coleção oficial inválida")
                byid = {}
                for row in raw:
                    if not isinstance(row, dict):
                        continue
                    ident = str(row.get("id") or "")
                    if not re.fullmatch(r"\d{1,20}", ident):
                        continue
                    ident = "STJ-" + str(int(ident))
                    if ident in allowed:
                        byid[ident] = row
                for rid, r in allowed.items():
                    if rid in hits:
                        continue
                    row = byid.get(rid)
                    if not row or fold(row.get("tipoDeDecisao")) != "acordao":
                        continue
                    ementa = str(row.get("ementa") or "")
                    if not ementa.strip():
                        continue
                    # Prioriza tema e tese oficiais + abertura da ementa.
                    # Não indexa referências genéricas no inteiro teor.
                    trie = tries[r["disciplina_id"]]
                    hit = set()
                    for fragment in (row.get("tema"), row.get("teseJuridica"), ementa[:1600]):
                        hit.update(find_terms(fragment, trie))
                    hits[rid] = sorted(hit)
                if len(hits) != len(items):
                    errors.append({"arquivo": url, "faltantes": len(items)-len(hits), "motivo": "Identificadores não localizados na fonte"})
            except (OSError, ValueError, TypeError, KeyError) as exc:
                errors.append({"arquivo": url, "faltantes": len(items)-len(hits), "motivo": str(exc)[:250]})
        sources[url] = {"signature": signature, "hits": hits}
        indexed.update(hits)
        print(f"[missões] {len(hits)}/{len(items)} registros indexados | {url.rsplit('/',1)[-1][:100]}", flush=True)
    return indexed, {"schema_version": SCHEMA, "taxonomy_hash": tax_hash, "sources": sources}, errors

def build_indexes(records, tax, indexed, errors):
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    grouped = collections.defaultdict(list)
    for r in records.values():
        grouped[r["disciplina_id"]].append(r)
    manifest = {"schema_version": SCHEMA, "updated_at": now, "disciplinas": [], "falhas": len(errors)}
    result = {}
    for slug, items in sorted(grouped.items()):
        if not re.fullmatch(r"[a-z0-9_]+", slug):
            raise ValueError("Identificador incompatível do banco")
        topics = tax.get(slug)
        total = len(items)
        if topics is None:
            manifest["disciplinas"].append({"id":slug,"nome":items[0]["disciplina"],"total":total,"indexed":0,"supported":False})
            continue
        bank_ids = {r["id"] for r in items}
        covered = bank_ids.intersection(indexed)
        byterm = collections.defaultdict(list)
        lookup = {}
        allowed_terms = {t for info in topics.values() for t in info["terms"]}
        for r in sorted(items, key=lambda r: (r.get("data_publicacao") or "", r["id"]), reverse=True):
            rid = r["id"]
            terms = [t for t in indexed.get(rid, []) if t in allowed_terms]
            if not terms:
                continue
            lookup[rid] = {"processo":r.get("processo") or rid, "tribunal":r.get("tribunal") or "", "data":r.get("data_publicacao") or ""}
            for t in terms:
                byterm[t].append(rid)
        file = f"materia-{slug}.json"
        result[file] = {"schema_version":SCHEMA,"disciplina_id":slug,"total":total,"indexed":len(covered),"updated_at":now,"topics":topics,"matches":dict(byterm),"records":lookup}
        manifest["disciplinas"].append({"id":slug,"nome":items[0]["disciplina"],"arquivo":file,"total":total,"indexed":len(covered),"supported":True})
    return manifest, result

def run(args):
    # Reutiliza o coletor original (inclui validação do manifesto e bloqueio de URLs não oficiais).
    import collect_jurisprudencia as collector
    records, _, previous = collector.read_existing(args.bank)
    if not records or len(records) != previous:
        raise ValueError("Banco original vazio ou incompatível; índice não alterado")
    tax = validate_tax(read_json(args.taxonomy))
    cache_file = args.output / "cache-indexacao.json"
    cache = read_json(cache_file) if cache_file.exists() else {}
    indexed, cache, errors = index_records(records, tax, lambda url: collector.rows_for({"url":url}), cache, collector.official)
    if not indexed:
        raise ValueError("Nenhuma fonte indexada. Índice anterior preservado; confira os logs.")
    manifest, indexes = build_indexes(records, tax, indexed, errors)
    for file, obj in indexes.items():
        put(args.output / file, obj)
    put(cache_file, cache)
    put(args.output / "manifest.json", manifest)
    print(f"Banco intacto: {len(records)} acórdãos. Indexados: {len(indexed)}. Fontes com falha: {len(errors)}")
    for err in errors:
        print(f"[aviso] {err['faltantes']} registros — {err['motivo']}")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--bank",type=Path,default=BANK)
    p.add_argument("--taxonomy",type=Path,default=TAX)
    p.add_argument("--output",type=Path,default=OUTPUT)
    try:
        run(p.parse_args())
    except (ValueError,OSError,KeyError,TypeError) as exc:
        sys.exit(f"Indexação não publicada: {exc}")
