#!/usr/bin/env python3
"""Validation of the LEX Extension over the example: baseline figures, what the module adds (V2)
and what the evidence link adds (V3). Writes reports/validation.md and reports/validation.json.

All queries run over one graph: core + Annex IV requirements + module + requirements graph +
instance graphs (examples/*.ttl, or the files given with --data), as in run_cqs.py and kpi.py.
Every variant (no instance data, projection, no links, withdrawal, leave-one-out) removes triples
from this graph, runs all queries in cq/ and adds the triples back. A query is answered when it
returns at least one row; its result set changes when the multiset of its rows changes. A
requirement is answered when it passes every step of the KPI 1.2 funnel of kpi.py. The terms of a
query are the IRIs in its body (comment and PREFIX lines removed), written as prefixed names or in
full. Named individuals are the IRIs typed in the instance graphs; hubs are the AI systems among
them and their providers and deployers (aidoc:isProvidedBy, aidoc:isDeployedBy).

JSON sections (reports/validation.md shows the main tables):
  meta                  git describe, branch, date, rdflib version, data files; SHA-256 of the
                        module, the requirements graph and each instance graph; one SHA-256 over
                        cq/*.rq
  module                classes, properties, concept schemes, concepts, triples; rdfs:subClassOf,
                        rdfs:domain and rdfs:range statements with a core term (union members
                        expanded); structural axioms (the predicates checked by check_module.py) to
                        other namespaces, by namespace; module classes and properties that occur in
                        no query; owl:disjointWith, restrictions, rdfs:subPropertyOf
  requirements          per framework and per AI Act article: requirements, competency questions,
                        formalised questions, requirements with a formalised question, answered,
                        evidenced (see links); lexreq:expectedEvidence literals; lexreq:usesTerm by
                        namespace
  funnel                the KPI 1.2 funnel of kpi.py per framework and in total, and the rate
  queries               answered queries, rows per query, queries whose body uses a module term, and
                        requirements with a formalised query that uses one
  selection             position of each formalised question among the questions of its
                        requirement; first word (What, How, other) of formalised and other questions
  term_mapping          rows of requirements/term-mapping.csv per decision; rows with a rationale
  alignments            mappings in alignments/proposed.ttl by predicate and by target vocabulary
  example               triples, named individuals, classes instantiated by namespace, module
                        classes instantiated and module properties used
  usesterm_consistency  formalised requirements whose queries use a term that lexreq:usesTerm does
                        not list, and those whose queries share no term with lexreq:usesTerm; a term
                        is an IRI declared in the core, the module or a reused vocabulary (the
                        known graph of kpi.py), RDF, RDFS, OWL and XSD terms excluded
  v2                    query_term_dependency: queries and requirements that depend on module
                        terms, per framework. substitution: module terms in queries that have a
                        skos:closeMatch, skos:broadMatch or skos:narrowMatch in DPV, DPV-AI, DPV AI
                        Act, AIRO or VAIR (skos:relatedMatch is reported apart and is no
                        counterpart); queries that use (i) no module term, (ii) only module terms
                        with a counterpart, (iii) at least one module term without. projection:
                        queries and requirements still answered when every instance triple with a
                        module term as predicate or object (which includes typing with a module
                        class) is removed
  v3                    negative_control: queries with rows when no instance data is loaded.
                        links: aidoc-lex:addressesRequirement links as returned by
                        queries/evidence_per_requirement.rq and queries/requirements_without_evidence.rq,
                        compared with the answered requirements and with the resources that the
                        requirement's own queries return; effect of deleting all links.
                        cross_framework: evidence items linked to requirements of two or more
                        frameworks (the matrix counts only these items), from the links and from
                        query results (an individual counts for a framework if a query of that
                        framework returns it; hubs excluded). withdrawal: the scenarios in
                        WITHDRAWAL below; a requirement loses all explicit evidence when it had a
                        link before and has none after, and its own queries become empty when it
                        was answered before and none of its formalised queries returns rows after;
                        the expected losses are compared with both. leave_one_out: queries whose
                        result set changes when one named individual is removed.

Self-check (exit code 1): the funnel equals the output of kpi.py and the rows per query equal the
output of run_cqs.py, both run on the same instance graphs; the two queries in queries/ agree on
which requirements have evidence; no query fails.
"""
from __future__ import annotations

import argparse
import collections
import contextlib
import csv
import datetime
import hashlib
import io
import json
import pathlib
import re
import statistics
import subprocess
import sys
import tempfile

import rdflib
from rdflib import Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS, SKOS
from rdflib.plugins.sparql import prepareQuery

import kpi
import run_cqs
from check_module import BUILTIN, REF_PREDICATES, union_members
from common import (AIACT_NS, CORE_NS, CORE_TTL, CQ_DIR, EXAMPLES_DIR, LEX_NS, MODULE_TTL, PREFIXES,
                    REPORTS, REQ_NS, REQUIREMENTS_TTL, ROOT, TERM_MAPPING_CSV, VENDOR, load_graph,
                    reference_graph)

REQ = Namespace(REQ_NS)
AIACT = Namespace(AIACT_NS)
CORE = Namespace(CORE_NS)
EX = "https://w3id.org/aidoc-ap/lex/example/"
ADDRESSES = URIRef(LEX_NS + "addressesRequirement")
EVIDENCE_RQ = ROOT / "queries" / "evidence_per_requirement.rq"
NO_EVIDENCE_RQ = ROOT / "queries" / "requirements_without_evidence.rq"
ALIGNMENTS_TTL = ROOT / "alignments" / "proposed.ttl"
SCHEMA = [CORE_TTL, VENDOR / "annex_4.ttl", MODULE_TTL, REQUIREMENTS_TTL]
FRAMEWORKS = ["AIAct", "ALTAI", "OECD", "GenderD32"]
COUNTERPART_VOCABS = tuple(PREFIXES[p] for p in ("dpv", "dpv-ai", "dpv-aiact", "airo", "vair"))
COUNTERPART_MATCHES = [SKOS.closeMatch, SKOS.broadMatch, SKOS.narrowMatch]
NAMESPACES = {**PREFIXES, "ex": EX, "rdf": str(RDF), "skos": str(SKOS),
              "foaf": "http://xmlns.com/foaf/0.1/", "freq": "http://purl.org/cld/freq/"}

# Withdrawal scenarios. Every triple with a removed IRI as subject or object is deleted. The
# expected losses (must_lose) and the requirements that must keep evidence (must_keep) were fixed
# by the authors from the wording of the AI Act and D3.2 before the links of the example were
# curated. Deviations are reported, not corrected. The authors leave ALTAI 5.1 undetermined in the
# bias assessment scenario: when it is lost it appears under unexpected losses and is not scored.
WITHDRAWAL = [
    {"name": "initial incident report", "remove": [EX + "IncidentReport_Initial"],
     "must_lose": ["aiact-art73-5"], "must_keep": ["aiact-art73-1", "aiact-art73-2", "aiact-art73-6"]},
    {"name": "bias assessment", "remove": [EX + "BiasAssessment_2026"],
     "must_lose": ["aiact-art10-2-f"], "must_keep": ["aiact-art10-2-g", "gender-01"]},
    {"name": "post-market monitoring system", "remove": [EX + "TalentScreenPMM"],
     "must_lose": ["aiact-art72-1", "aiact-art17-1-h"], "must_keep": ["aiact-art9-2-c", "aiact-art12-2-b"]},
]

PREFIX_LINE = re.compile(r"^\s*PREFIX\s+([\w-]*):\s*<([^>]*)>", re.I | re.M)
IRI_REF = re.compile(r"<([^<>\s]+)>")
STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')
PNAME = re.compile(r"(?<![\w?$:-])([A-Za-z][\w-]*)?:(\w(?:[\w.-]*[\w-])?)")


# ---------------------------------------------------------------- helpers

def short(iri) -> str:
    s = str(iri)
    for prefix, ns in sorted(NAMESPACES.items(), key=lambda kv: -len(kv[1])):
        if s.startswith(ns):
            return f"{prefix}:{s[len(ns):]}"
    return f"<{s}>"


def namespace(iri) -> str:
    s = short(iri)
    return re.sub(r"[^#/]*$", "", str(iri)) if s.startswith("<") else s.split(":", 1)[0]


def rid(r) -> str:
    return str(r).split("#", 1)[1]


def rel(path) -> str:
    p = pathlib.Path(path).resolve()
    return p.relative_to(ROOT).as_posix() if p.is_relative_to(ROOT) else str(p)


def sha256(path) -> str:
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def git(*args) -> str:
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    return r.stdout.strip()


def counts(counter) -> dict:
    """A Counter as a dict sorted by key (numbers numerically)."""
    return {str(k): counter[k] for k in sorted(counter, key=lambda k: (isinstance(k, str), k))}


def spread(values) -> dict:
    v = sorted(values)
    if not v:
        return {"min": None, "q1": None, "median": None, "q3": None, "max": None}
    q = statistics.quantiles(v, n=4, method="inclusive") if len(v) > 1 else [v[0]] * 3
    return {"min": v[0], "q1": q[0], "median": q[1], "q3": q[2], "max": v[-1]}


def body(text: str) -> str:
    """Query text without comment and PREFIX lines."""
    return "\n".join(line for line in text.splitlines()
                     if not line.lstrip().startswith("#") and not PREFIX_LINE.match(line))


def query_terms(text: str) -> set:
    prefixes = dict(PREFIX_LINE.findall(text))
    b = body(text)
    terms = {URIRef(i) for i in IRI_REF.findall(b)}
    b = re.sub(r"#.*", "", STRING.sub('""', IRI_REF.sub(" ", b)))
    terms |= {URIRef(prefixes[p] + local) for p, local in PNAME.findall(b) if p in prefixes}
    return terms


class Query:
    def __init__(self, path: pathlib.Path):
        self.file = rel(path)
        self.text = path.read_text(encoding="utf-8")
        self.terms = query_terms(self.text)
        self.lex_terms = {t for t in self.terms if str(t).startswith(LEX_NS)}
        try:
            self.prepared = prepareQuery(self.text)
        except Exception:  # noqa: BLE001
            self.prepared = None


def run(g, q: Query):
    """Multiset of result rows, or None if the query fails."""
    if q.prepared is None:
        return None
    try:
        return collections.Counter(tuple(row) for row in g.query(q.prepared))
    except Exception:  # noqa: BLE001
        return None


def run_all(g, queries) -> dict:
    return {q.file: run(g, q) for q in queries}


def nrows(result) -> int:
    return sum(result.values()) if result else 0


def changed(base: dict, other: dict) -> list:
    return sorted(f for f in base if base[f] != other[f])


@contextlib.contextmanager
def without(g, triples):
    """Remove triples (all of them in g) for the duration of the block."""
    triples = list(dict.fromkeys(triples))
    for t in triples:
        g.remove(t)
    try:
        yield
    finally:
        for t in triples:
            g.add(t)


def call_main(module, argv) -> None:
    saved = sys.argv
    sys.argv = [module.__file__, *argv]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            module.main()
    finally:
        sys.argv = saved


def table_cells(md: str):
    for line in md.splitlines():
        if line.startswith("| "):
            yield [c.strip() for c in line.strip().strip("|").split("|")]


def reference_results(instance_files) -> tuple[dict, dict]:
    """Funnel of kpi.py and rows per query of run_cqs.py on the same instance graphs."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        (tmp / "examples").mkdir()
        for k, p in enumerate(instance_files):
            (tmp / "examples" / f"{k:03d}.ttl").symlink_to(pathlib.Path(p).resolve())
        saved = kpi.EXAMPLES_DIR
        kpi.EXAMPLES_DIR = tmp / "examples"
        try:
            call_main(kpi, ["--md", str(tmp / "kpi.md")])
        finally:
            kpi.EXAMPLES_DIR = saved
        call_main(run_cqs, ["--md", str(tmp / "cq.md"), "--data", *map(str, instance_files)])
        kpi_md = (tmp / "kpi.md").read_text(encoding="utf-8")
        cq_md = (tmp / "cq.md").read_text(encoding="utf-8")
    funnel = {c[0]: dict(zip(kpi.STEPS, map(int, c[1:]))) for c in table_cells(kpi_md)
              if len(c) == len(kpi.STEPS) + 1 and c[1].isdigit()}
    rows = {f"cq/{c[0]}": (int(c[-1]) if c[-1].isdigit() else None) for c in table_cells(cq_md) if c[0].endswith(".rq")}
    return funnel, rows


# ---------------------------------------------------------------- requirements

def requirement_info(reqs, known) -> dict:
    info = {}
    for r in reqs.subjects(RDF.type, REQ.Requirement):
        fw = str(reqs.value(r, REQ.framework)).split("#")[-1]
        cqs = sorted(reqs.objects(r, AIACT.hasCompetencyQuestion), key=str)
        m = re.match(r"Article (\d+)", str(reqs.value(r, REQ.section) or ""))
        info[r] = {
            "id": rid(r), "framework": fw, "sort": str(reqs.value(r, REQ.sortKey)),
            "article": int(m.group(1)) if m and fw == "AIAct" else None,
            "cqs": cqs,
            "formal": [q for q in cqs if reqs.value(q, REQ.formalisedBy) is not None],
            "files": sorted({str(f) for q in cqs for f in reqs.objects(q, REQ.formalisedBy)}),
            "uses": set(reqs.objects(r, REQ.usesTerm)),
            "declared": all((t, None, None) in known for t in reqs.objects(r, REQ.usesTerm)),
        }
    return dict(sorted(info.items(), key=lambda kv: kv[1]["sort"]))


def funnel_steps(i, results) -> list:
    return [True, i["declared"], bool(i["cqs"]), bool(i["files"]), any(nrows(results.get(f)) for f in i["files"])]


def answered(info, results) -> set:
    return {r for r, i in info.items() if all(funnel_steps(i, results))}


def funnel(info, results) -> dict:
    out = {fw: dict.fromkeys(kpi.STEPS, 0) for fw in FRAMEWORKS + ["total"]}
    for i in info.values():
        steps = funnel_steps(i, results)
        for k, name in enumerate(kpi.STEPS):
            if all(steps[:k + 1]):
                out[i["framework"]][name] += 1
                out["total"][name] += 1
    return out


def ids(info, reqs) -> list:
    return [info[r]["id"] for r in sorted(reqs, key=lambda r: info[r]["sort"])]


def per_framework(info, reqs) -> dict:
    return {fw: len([r for r in reqs if info[r]["framework"] == fw]) for fw in FRAMEWORKS}


# ---------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--md", default=str(REPORTS / "validation.md"))
    ap.add_argument("--json", default=str(REPORTS / "validation.json"))
    ap.add_argument("--data", nargs="*", help="instance graphs to use instead of examples/*.ttl")
    args = ap.parse_args()
    instance_files = [pathlib.Path(d) for d in args.data] if args.data else sorted(EXAMPLES_DIR.glob("*.ttl"))

    schema = load_graph(SCHEMA)
    inst = load_graph(instance_files)
    g = schema + inst
    instance_only = [t for t in inst if t not in schema]
    module = load_graph([MODULE_TTL])
    reqs = load_graph([REQUIREMENTS_TTL])
    known = load_graph([CORE_TTL, VENDOR / "annex_4.ttl", MODULE_TTL]) + reference_graph()
    align = load_graph([ALIGNMENTS_TTL])
    queries = [Query(p) for p in sorted(CQ_DIR.glob("*.rq"))]
    evidence_q, no_evidence_q = Query(EVIDENCE_RQ), Query(NO_EVIDENCE_RQ)
    info = requirement_info(reqs, known)
    file_req = {f: r for r, i in info.items() for f in i["files"]}

    def evidence(graph) -> dict:
        """Requirement -> set of evidence items, from queries/evidence_per_requirement.rq."""
        out = {r: set() for r in info}
        for row in run(graph, evidence_q) or ():
            if row[3] is not None:
                out.setdefault(row[1], set()).add(row[3])
        return out

    def state(graph) -> dict:
        res = run_all(graph, queries)
        return {"results": res, "answered_queries": {f for f, r in res.items() if nrows(r)},
                "answered": answered(info, res), "evidence": evidence(graph)}

    base = state(g)
    res = base["results"]
    errors = sorted(f for f, r in res.items() if r is None)
    integrated = base["answered"]
    ev = base["evidence"]
    evidenced = {r for r, items in ev.items() if items}
    individuals = sorted({s for s in inst.subjects(RDF.type, None) if isinstance(s, URIRef)}, key=str)
    systems = {s for s in individuals if (s, RDF.type, CORE.AISystem) in inst}
    hubs = sorted(systems | {o for s in systems for p in (CORE.isProvidedBy, CORE.isDeployedBy)
                             for o in inst.objects(s, p)}, key=str)
    returned = {f: {v for row in (r or ()) for v in row if isinstance(v, URIRef)} for f, r in res.items()}

    lex = lambda t: isinstance(t, URIRef) and str(t).startswith(LEX_NS)  # noqa: E731
    classes = sorted({s for s in module.subjects(RDF.type, OWL.Class) if lex(s)}, key=str)
    objprops = sorted({s for s in module.subjects(RDF.type, OWL.ObjectProperty) if lex(s)}, key=str)
    dataprops = sorted({s for s in module.subjects(RDF.type, OWL.DatatypeProperty) if lex(s)}, key=str)
    schemes = sorted({s for s in module.subjects(RDF.type, SKOS.ConceptScheme) if lex(s)}, key=str)
    concepts = sorted({s for s in module.subjects(RDF.type, SKOS.Concept) if lex(s)}, key=str)
    props = objprops + dataprops

    def kind(t) -> str:
        return ("class" if t in classes else "property" if t in props
                else "concept" if t in concepts or t in schemes else "other")

    report = {}

    # ---- meta
    cq_hash = hashlib.sha256()
    for p in sorted(CQ_DIR.glob("*.rq")):
        cq_hash.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
    report["meta"] = {
        "git_describe": git("describe", "--tags", "--always", "--dirty"),
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
        "date": datetime.date.today().isoformat(),
        "rdflib": rdflib.__version__,
        "data_files": [rel(p) for p in SCHEMA + instance_files],
        "sha256": {"module": sha256(MODULE_TTL), "requirements": sha256(REQUIREMENTS_TTL),
                   "instance_graphs": {rel(p): sha256(p) for p in instance_files},
                   "cq_combined": cq_hash.hexdigest()},
    }

    # ---- module
    core_statements, external, builtin = set(), collections.Counter(), 0
    for t in classes + props:
        for p in REF_PREDICATES:
            for o in module.objects(t, p):
                for m in union_members(module, o):
                    if not isinstance(m, URIRef) or lex(m):
                        continue
                    if p in (RDFS.subClassOf, RDFS.domain, RDFS.range) and str(m).startswith(CORE_NS):
                        core_statements.add((t, p, m))
                    if str(m).startswith(BUILTIN):
                        builtin += 1
                    else:
                        external[namespace(m)] += 1
    in_queries = set().union(*(q.lex_terms for q in queries))
    report["module"] = {
        "classes": len(classes), "object_properties": len(objprops), "datatype_properties": len(dataprops),
        "concept_schemes": len(schemes), "concepts": len(concepts), "triples": len(module),
        "core_attachment": {
            "statements": len(core_statements),
            "by_predicate": counts(collections.Counter(short(p) for _, p, _ in core_statements)),
            "distinct_core_terms": len({m for _, _, m in core_statements}),
        },
        "external_axioms_by_namespace": counts(external),
        "builtin_axiom_targets": builtin,
        "terms_in_queries": len([t for t in classes + props if t in in_queries]),
        "terms_total": len(classes + props),
        "terms_in_no_query": sorted(short(t) for t in classes + props if t not in in_queries),
        "disjoint_with": len(list(module.triples((None, OWL.disjointWith, None)))),
        "restrictions": len(set(module.subjects(RDF.type, OWL.Restriction))),
        "sub_property_of": len(list(module.triples((None, RDFS.subPropertyOf, None)))),
    }

    # ---- requirements
    def req_row(rs) -> dict:
        rs = set(rs)
        return {"requirements": len(rs),
                "competency_questions": sum(len(info[r]["cqs"]) for r in rs),
                "formalised_questions": sum(len(info[r]["formal"]) for r in rs),
                "with_formalised_question": sum(1 for r in rs if info[r]["files"]),
                "answered": len(rs & integrated), "evidenced": len(rs & evidenced)}

    articles = sorted({i["article"] for i in info.values() if i["article"] is not None})
    uses = list(reqs.objects(None, REQ.usesTerm))
    report["requirements"] = {
        "per_framework": {fw: req_row(r for r in info if info[r]["framework"] == fw) for fw in FRAMEWORKS},
        "aiact_per_article": {f"Article {a}": req_row(r for r in info if info[r]["article"] == a) for a in articles},
        "total": req_row(info),
        "expected_evidence_literals": len(list(reqs.triples((None, REQ.expectedEvidence, None)))),
        "uses_term": {
            "triples": len(uses), "distinct_terms": len(set(uses)),
            "distinct_terms_by_namespace": counts(collections.Counter(namespace(t) for t in set(uses))),
            "occurrences_by_namespace": counts(collections.Counter(namespace(t) for t in uses)),
        },
    }

    # ---- funnel
    fun = funnel(info, res)
    total = fun["total"]
    report["funnel"] = {"steps": kpi.STEPS, "per_framework": {fw: fun[fw] for fw in FRAMEWORKS},
                        "total": total, "rate": round(total["answered"] / total["requirements"], 4),
                        "target": kpi.TARGET}

    # ---- queries
    formalised = [r for r, i in info.items() if i["files"]]
    query_by_file = {q.file: q for q in queries}
    uses_lex = lambda r: any(query_by_file[f].lex_terms for f in info[r]["files"] if f in query_by_file)  # noqa: E731
    row_counts = [nrows(res[q.file]) for q in queries]
    report["queries"] = {
        "total": len(queries), "answered": len(base["answered_queries"]), "errors": errors,
        "rows_total": sum(row_counts),
        "rows_per_query": {"min": min(row_counts), "median": statistics.median(row_counts), "max": max(row_counts),
                           "histogram": counts(collections.Counter(row_counts))},
        "rows": {q.file: nrows(res[q.file]) for q in queries},
        "using_module_terms": sum(1 for q in queries if q.lex_terms),
        "using_no_module_term": sum(1 for q in queries if not q.lex_terms),
        "requirements_with_formalised_query": len(formalised),
        "requirements_with_query_using_module_term": sum(1 for r in formalised if uses_lex(r)),
        "requirements_with_no_query_using_module_term": sum(1 for r in formalised if not uses_lex(r)),
    }

    # ---- selection
    positions = collections.Counter()
    words = {"formalised": collections.Counter(), "not_formalised": collections.Counter()}
    for r, i in info.items():
        for q in i["cqs"]:
            is_formal = q in i["formal"]
            if is_formal:
                positions[int(re.search(r"-cq(\d+)$", str(q)).group(1))] += 1
            first = (str(reqs.value(q, RDFS.label) or "").split() or [""])[0]
            words["formalised" if is_formal else "not_formalised"][first if first in ("What", "How") else "other"] += 1
    report["selection"] = {
        "position_of_formalised_question": {f"cq{k}": positions[k] for k in sorted(positions)},
        "first_word": {k: {"questions": sum(c.values()),
                           **{w: c[w] for w in ("What", "How", "other")},
                           "share": {w: round(c[w] / sum(c.values()), 3) if c else 0.0 for w in ("What", "How", "other")}}
                       for k, c in words.items()},
    }

    # ---- term mapping
    rows = list(csv.DictReader(open(TERM_MAPPING_CSV, encoding="utf-8")))
    report["term_mapping"] = {
        "rows": len(rows), "per_decision": counts(collections.Counter(r["decision"] for r in rows)),
        "with_rationale": sum(1 for r in rows if r["rationale"].strip()),
    }

    # ---- alignments
    mappings = [(s, p, o) for s, p, o in align if str(p).startswith(str(SKOS)) and str(p).endswith("Match")]
    report["alignments"] = {
        "total": len(mappings),
        "by_predicate": counts(collections.Counter(short(p) for _, p, _ in mappings)),
        "by_target_vocabulary": counts(collections.Counter(namespace(o) for _, _, o in mappings)),
    }

    # ---- example
    types = set(inst.objects(None, RDF.type))
    used_preds = set(inst.predicates())
    report["example"] = {
        "triples": len(inst), "named_individuals": len(individuals),
        "classes_instantiated": len(types),
        "classes_instantiated_by_namespace": counts(collections.Counter(namespace(t) for t in types)),
        "module_classes_instantiated": len([c for c in classes if c in types]), "module_classes": len(classes),
        "module_properties_used": len([p for p in props if p in used_preds]), "module_properties": len(props),
    }

    # ---- usesTerm consistency
    def onto_terms(q: Query) -> set:
        return {t for t in q.terms if not str(t).startswith(BUILTIN) and (t, None, None) in known}

    extra_reqs, disjoint_reqs, missing = [], [], collections.Counter()
    for r in formalised:
        qterms = set().union(*(onto_terms(query_by_file[f]) for f in info[r]["files"] if f in query_by_file))
        extra = qterms - info[r]["uses"]
        if extra:
            extra_reqs.append(r)
            missing.update(namespace(t) for t in extra)
        if not qterms & info[r]["uses"]:
            disjoint_reqs.append(r)
    report["usesterm_consistency"] = {
        "formalised_requirements": len(formalised),
        "with_query_term_not_in_uses_term": len(extra_reqs),
        "unlisted_term_occurrences_by_namespace": counts(missing),
        "sharing_no_term": len(disjoint_reqs), "sharing_no_term_ids": ids(info, disjoint_reqs),
    }

    # ---- V2
    report["v2"] = v2 = {}
    v2["query_term_dependency"] = {
        "total": {k: report["queries"][k] for k in ("total", "using_module_terms", "using_no_module_term",
                                                     "requirements_with_formalised_query",
                                                     "requirements_with_query_using_module_term")},
        "per_framework": {fw: {
            "queries": sum(1 for q in queries if file_req.get(q.file) in info and info[file_req[q.file]]["framework"] == fw),
            "using_module_terms": sum(1 for q in queries if q.lex_terms and file_req.get(q.file) in info
                                      and info[file_req[q.file]]["framework"] == fw),
            "requirements_with_formalised_query": sum(1 for r in formalised if info[r]["framework"] == fw),
            "requirements_with_query_using_module_term": sum(1 for r in formalised if info[r]["framework"] == fw and uses_lex(r)),
        } for fw in FRAMEWORKS},
    }

    module_terms = set(classes) | set(props) | set(concepts) | set(schemes)
    used_terms = sorted(in_queries & module_terms, key=str)

    def targets(t, preds) -> list:
        return sorted(short(o) for p in preds for o in align.objects(t, p) if str(o).startswith(COUNTERPART_VOCABS))

    counterpart = {t: targets(t, COUNTERPART_MATCHES) for t in used_terms}
    related = {t: targets(t, [SKOS.relatedMatch]) for t in used_terms}
    by_kind = {}
    for k in ("class", "property", "concept"):
        ts = [t for t in used_terms if kind(t) == k]
        by_kind[k] = {"used_in_queries": len(ts),
                      "with_counterpart": len([t for t in ts if counterpart[t]]),
                      "related_match_only": len([t for t in ts if not counterpart[t] and related[t]]),
                      "without_counterpart": len([t for t in ts if not counterpart[t]])}
    classes_of_queries = collections.Counter()
    missing_kinds = collections.Counter()
    for q in queries:
        used = q.lex_terms & module_terms
        if not used:
            classes_of_queries["i_no_module_term"] += 1
        elif all(counterpart[t] for t in used):
            classes_of_queries["ii_all_with_counterpart"] += 1
        else:
            classes_of_queries["iii_some_without_counterpart"] += 1
            missing_kinds["+".join(sorted({kind(t) for t in used if not counterpart[t]}))] += 1
    v2["substitution"] = {
        "target_vocabularies": ["dpv", "dpv-ai", "dpv-aiact", "airo", "vair"],
        "module_terms_in_queries": len(used_terms), "by_kind": by_kind,
        "with_counterpart": {short(t): counterpart[t] for t in used_terms if counterpart[t]},
        "related_match_only": {short(t): related[t] for t in used_terms if not counterpart[t] and related[t]},
        "without_counterpart": sorted(short(t) for t in used_terms if not counterpart[t]),
        "queries": {k: classes_of_queries[k] for k in ("i_no_module_term", "ii_all_with_counterpart",
                                                         "iii_some_without_counterpart")},
        "queries_iii_by_kind_of_missing_terms": counts(missing_kinds),
        "queries_iii_missing_a_property": sum(n for k, n in missing_kinds.items() if "property" in k.split("+")),
        "queries_iii_missing_a_class": sum(n for k, n in missing_kinds.items() if "class" in k.split("+")),
    }

    projected = [t for t in instance_only if lex(t[1]) or lex(t[2])]
    with without(g, projected):
        proj = state(g)
    v2["projection"] = {
        "instance_triples": len(inst), "triples_removed": len(projected), "triples_kept": len(inst) - len(projected),
        "queries_answered": len(proj["answered_queries"]), "queries_total": len(queries),
        "requirements_answered": len(proj["answered"]), "requirements_answered_before": len(integrated),
        "requirements_answered_per_framework": per_framework(info, proj["answered"]),
        "requirements_no_longer_answered": ids(info, integrated - proj["answered"]),
    }

    # ---- V3
    report["v3"] = v3 = {}
    with without(g, instance_only):
        neg = run_all(g, queries)
    v3["negative_control"] = {"queries_with_rows": sorted(f for f, r in neg.items() if nrows(r)),
                              "count": sum(1 for r in neg.values() if nrows(r))}

    link_triples = list(g.triples((None, ADDRESSES, None)))
    pairs = sorted(((r, e) for r, items in ev.items() for e in items), key=lambda p: (info[p[0]]["sort"], str(p[1])))
    no_ev_ids = {str(row[1]) for row in run(g, no_evidence_q) or ()}
    per_item = collections.Counter(e for _, e in pairs)
    agree, disagree, no_query = 0, [], 0
    for r, e in pairs:
        if not info[r]["files"]:
            no_query += 1
        elif any(e in returned.get(f, ()) for f in info[r]["files"]):
            agree += 1
        else:
            disagree.append([info[r]["id"], short(e)])
    with without(g, link_triples):
        nolinks = state(g)
    v3["links"] = {
        "link_triples": len(link_triples),
        "link_triples_to_lex_requirements": len(pairs),
        "link_triples_to_other_targets": counts(collections.Counter(short(o) for _, _, o in link_triples if o not in info)),
        "evidence_items": len(per_item),
        "evidence_items_all_targets": len({s for s, _, _ in link_triples}),
        "requirements_evidenced": len(evidenced),
        "requirements_evidenced_per_framework": per_framework(info, evidenced),
        "requirements_without_evidence": len(no_ev_ids),
        "evidenced_not_answered": ids(info, evidenced - integrated),
        "answered_not_evidenced": ids(info, integrated - evidenced),
        "links_per_item": {"max": max(per_item.values(), default=0),
                           "median": statistics.median(per_item.values()) if per_item else 0,
                           "most_linked": [[short(e), n] for e, n in sorted(per_item.items(), key=lambda kv: (-kv[1], short(kv[0])))[:10]]},
        "links_per_requirement": counts(collections.Counter(len(items) for items in ev.values())),
        "agreement_with_own_queries": {"links_with_formalised_requirement": len(pairs) - no_query,
                                       "item_returned_by_own_query": agree, "item_not_returned": disagree},
        "without_links": {"queries_answered": len(nolinks["answered_queries"]),
                          "requirements_answered": len(nolinks["answered"]),
                          "queries_changed": changed(res, nolinks["results"]),
                          "queries_no_longer_answered": sorted(base["answered_queries"] - nolinks["answered_queries"])},
    }

    def matrix(item_fws: dict) -> dict:
        multi = {e: fws for e, fws in item_fws.items() if len(fws) >= 2}
        return {"items": len(item_fws), "items_multi_framework": len(multi),
                "matrix": {a: {b: sum(1 for fws in multi.values() if a in fws and b in fws) for b in FRAMEWORKS} for a in FRAMEWORKS},
                "items_by_number_of_frameworks": {str(k): sum(1 for f in item_fws.values() if len(f) == k)
                                                  for k in range(1, len(FRAMEWORKS) + 1)}}

    link_fws = collections.defaultdict(set)
    for r, e in pairs:
        link_fws[e].add(info[r]["framework"])
    query_fws = collections.defaultdict(set)
    named = set(individuals) - set(hubs)
    for f, values in returned.items():
        if f in file_req:
            for v in values & named:
                query_fws[v].add(info[file_req[f]]["framework"])
    v3["cross_framework"] = {"frameworks": FRAMEWORKS, "hubs": [short(h) for h in hubs],
                             "from_links": matrix(link_fws), "from_query_results": matrix(query_fws)}

    v3["withdrawal"] = []
    for sc in WITHDRAWAL:
        removed_iris = {URIRef(i) for i in sc["remove"]}
        triples = [t for i in removed_iris for t in (*g.triples((i, None, None)), *g.triples((None, None, i)))]
        with without(g, triples):
            after = state(g)
        lost_ev = {r for r in evidenced if not after["evidence"].get(r)}
        lost_q = integrated - after["answered"]

        def compare(lost) -> dict:
            got = set(ids(info, lost))
            return {"hits": sorted(set(sc["must_lose"]) & got), "misses": sorted(set(sc["must_lose"]) - got),
                    "unexpected_losses": sorted(got - set(sc["must_lose"])),
                    "must_keep_lost": sorted(set(sc["must_keep"]) & got)}
        v3["withdrawal"].append({
            "name": sc["name"], "remove": [short(i) for i in sorted(removed_iris, key=str)],
            "must_lose": sc["must_lose"], "must_keep": sc["must_keep"], "triples_removed": len(set(triples)),
            "requirements_losing_all_evidence": ids(info, lost_ev),
            "requirements_whose_queries_become_empty": ids(info, lost_q),
            "queries_become_empty": sorted(base["answered_queries"] - after["answered_queries"]),
            "queries_changed": changed(res, after["results"]),
            "comparison_explicit_evidence": compare(lost_ev), "comparison_queries": compare(lost_q),
        })

    reacts, empties = {}, {}
    for ind in individuals:
        triples = [*g.triples((ind, None, None)), *g.triples((None, None, ind))]
        with without(g, triples):
            after = run_all(g, queries)
        reacts[ind] = set(changed(res, after))
        empties[ind] = {f for f in base["answered_queries"] if not nrows(after[f])}
    support = {q.file: sum(1 for i in individuals if q.file in reacts[i]) for q in queries}
    support_nohub = {q.file: sum(1 for i in named if q.file in reacts[i]) for q in queries}
    react_any = {f for i in individuals for f in reacts[i]}
    react_nohub = {f for i in named for f in reacts[i]}
    v3["leave_one_out"] = {
        "individuals": len(individuals), "hubs": [short(h) for h in hubs],
        "queries_reacting": len(react_any), "queries_not_reacting": sorted(set(res) - react_any),
        "queries_reacting_without_hubs": len(react_nohub),
        "queries_reacting_only_to_hubs": sorted(react_any - react_nohub),
        "support_per_query": spread(support.values()), "support_per_query_without_hubs": spread(support_nohub.values()),
        "individuals_affecting_a_query": sum(1 for i in individuals if reacts[i]),
        "individuals_affecting_no_query": sorted(short(i) for i in individuals if not reacts[i]),
        "per_hub": {short(h): {"queries_changed": len(reacts[h]), "queries_emptied": len(empties[h])} for h in hubs},
    }

    # ---- self-check
    ref_funnel, ref_rows = reference_results(instance_files)
    problems = []
    mine = {**{fw: fun[fw] for fw in FRAMEWORKS}, "total": fun["total"]}
    if ref_funnel != mine:
        problems.append(f"funnel differs from kpi.py: {ref_funnel} != {mine}")
    my_rows = {f: (nrows(r) if r is not None else None) for f, r in res.items()}
    if ref_rows != my_rows:
        diff = sorted(f for f in set(ref_rows) | set(my_rows) if ref_rows.get(f) != my_rows.get(f))
        problems.append(f"rows per query differ from run_cqs.py: {diff}")
    if set(ids(info, evidenced)) & no_ev_ids or set(ids(info, evidenced)) | no_ev_ids != {i["id"] for i in info.values()}:
        problems.append("queries/evidence_per_requirement.rq and queries/requirements_without_evidence.rq disagree")
    if errors or evidence_q.prepared is None or no_evidence_q.prepared is None:
        problems.append(f"queries fail: {errors}")
    report["self_check"] = {"passed": not problems, "problems": problems}

    REPORTS.mkdir(exist_ok=True)
    pathlib.Path(args.json).write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    pathlib.Path(args.md).write_text(markdown(report), encoding="utf-8")
    print(f"KPI 1.2: {total['answered']}/{total['requirements']} = {report['funnel']['rate']:.3f}; "
          f"{report['queries']['answered']}/{report['queries']['total']} queries answered")
    print(f"links: {len(link_triples)} triples, {len(evidenced)} requirements evidenced, "
          f"{len(integrated - evidenced)} answered but not evidenced; negative control: {v3['negative_control']['count']} queries with rows")
    print(f"V2: {v2['projection']['requirements_answered']} requirements answered without module terms; "
          f"queries (i)/(ii)/(iii): {'/'.join(str(n) for n in v2['substitution']['queries'].values())}")
    print("self-check: " + ("passed" if not problems else "FAILED\n  " + "\n  ".join(problems)))
    print(f"wrote {rel(args.md)} and {rel(args.json)}")
    return 0 if not problems else 1


# ---------------------------------------------------------------- Markdown

def table(head, rows) -> str:
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def listing(items) -> str:
    return ", ".join(f"`{i}`" for i in items) if items else "none"


def markdown(rep: dict) -> str:
    m, rq, fu, q, v2, v3 = rep["module"], rep["requirements"], rep["funnel"], rep["queries"], rep["v2"], rep["v3"]
    meta = rep["meta"]
    out = ["# Validation", ""]
    out += [f"Checkout `{meta['git_describe']}` on branch `{meta['branch']}`, {meta['date']}, rdflib {meta['rdflib']}. "
            f"Instance graphs: {listing(meta['sha256']['instance_graphs'])}. "
            f"Self-check: {'passed' if rep['self_check']['passed'] else 'FAILED: ' + '; '.join(rep['self_check']['problems'])}.", ""]

    out += ["## Module", "", table(["Classes", "Object properties", "Datatype properties", "Concept schemes", "Concepts", "Triples"],
                                   [[m["classes"], m["object_properties"], m["datatype_properties"], m["concept_schemes"], m["concepts"], m["triples"]]]), ""]
    ca = m["core_attachment"]
    out += [f"{ca['statements']} subClassOf, domain and range statements attach the module to {ca['distinct_core_terms']} core terms. "
            f"Structural axioms to other namespaces: " + ", ".join(f"{k} {v}" for k, v in m["external_axioms_by_namespace"].items())
            + f" (XSD, RDF, RDFS and OWL targets: {m['builtin_axiom_targets']}). "
            f"{m['terms_in_queries']} of {m['terms_total']} module classes and properties occur in a query; not in any query: {listing(m['terms_in_no_query'])}. "
            f"owl:disjointWith: {m['disjoint_with']}, restrictions: {m['restrictions']}, rdfs:subPropertyOf: {m['sub_property_of']}.", ""]

    head = ["", "Requirements", "CQs", "Formalised CQs", "With formalised CQ", "Answered", "Evidenced"]
    keys = ["requirements", "competency_questions", "formalised_questions", "with_formalised_question", "answered", "evidenced"]
    out += ["## Requirements", "", table(head, [[fw] + [r[k] for k in keys] for fw, r in rq["per_framework"].items()]
                                          + [["total"] + [rq["total"][k] for k in keys]]), "",
            "AI Act per article:", "", table(head, [[a] + [r[k] for k in keys] for a, r in rq["aiact_per_article"].items()]), ""]
    ut = rq["uses_term"]
    out += [f"{rq['expected_evidence_literals']} expected evidence literals. lexreq:usesTerm: {ut['triples']} triples, "
            f"{ut['distinct_terms']} distinct terms; by namespace (distinct terms / occurrences): "
            + ", ".join(f"{k} {ut['distinct_terms_by_namespace'][k]}/{ut['occurrences_by_namespace'][k]}" for k in ut["distinct_terms_by_namespace"]) + ".", ""]

    out += ["## Funnel (KPI 1.2)", "", table(["Framework"] + fu["steps"], [[fw] + list(r.values()) for fw, r in fu["per_framework"].items()]
                                              + [["total"] + list(fu["total"].values())]), "",
            f"Rate {fu['total']['answered']}/{fu['total']['requirements']} = {fu['rate']:.3f} (target {fu['target']:.2f}).", ""]

    rp = q["rows_per_query"]
    out += ["## Queries", "",
            f"{q['answered']} of {q['total']} queries return rows ({q['rows_total']} rows; per query min {rp['min']}, median {rp['median']}, max {rp['max']}). "
            f"Errors: {listing(q['errors'])}. {q['using_module_terms']} queries use a module term in their body, {q['using_no_module_term']} use none. "
            f"Of {q['requirements_with_formalised_query']} requirements with a formalised query, {q['requirements_with_query_using_module_term']} have one that uses a module term.", "",
            table(["Rows", "Queries"], list(rp["histogram"].items())), ""]

    sel = rep["selection"]
    out += ["## Selection of formalised questions", "",
            "Position among the questions of the requirement: " + ", ".join(f"{k} {v}" for k, v in sel["position_of_formalised_question"].items()) + ".", "",
            table(["Questions", "Total", "What", "How", "Other"],
                  [[k.replace("_", " "), c["questions"]] + [f"{c[w]} ({c['share'][w]:.0%})" for w in ("What", "How", "other")] for k, c in sel["first_word"].items()]), ""]

    tm, al = rep["term_mapping"], rep["alignments"]
    out += ["## Term mapping and alignments", "",
            f"requirements/term-mapping.csv: {tm['rows']} rows; " + ", ".join(f"{k} {v}" for k, v in tm["per_decision"].items())
            + f"; {tm['with_rationale']} rows with a rationale.", "",
            f"alignments/proposed.ttl: {al['total']} mappings; by predicate " + ", ".join(f"{k} {v}" for k, v in al["by_predicate"].items())
            + "; by target vocabulary " + ", ".join(f"{k} {v}" for k, v in al["by_target_vocabulary"].items()) + ".", ""]

    ex, uc = rep["example"], rep["usesterm_consistency"]
    out += ["## Example", "",
            f"{ex['triples']} triples, {ex['named_individuals']} named individuals, {ex['classes_instantiated']} classes instantiated ("
            + ", ".join(f"{k} {v}" for k, v in ex["classes_instantiated_by_namespace"].items()) + "). "
            f"Module classes instantiated: {ex['module_classes_instantiated']} of {ex['module_classes']}; module properties used: "
            f"{ex['module_properties_used']} of {ex['module_properties']}.", "",
            "## usesTerm consistency", "",
            f"Of {uc['formalised_requirements']} formalised requirements, {uc['with_query_term_not_in_uses_term']} have a query that uses a term "
            f"not listed in lexreq:usesTerm (unlisted terms per requirement, summed by namespace: " + ", ".join(f"{k} {v}" for k, v in uc["unlisted_term_occurrences_by_namespace"].items())
            + f"); {uc['sharing_no_term']} share no term with it: {listing(uc['sharing_no_term_ids'])}.", ""]

    qd, sb, pj = v2["query_term_dependency"], v2["substitution"], v2["projection"]
    out += ["## V2: what the module adds", "", "### Dependency of queries on module terms", "",
            table(["Framework", "Queries", "Using a module term", "Requirements with query", "With a query using a module term"],
                  [[fw, r["queries"], r["using_module_terms"], r["requirements_with_formalised_query"], r["requirements_with_query_using_module_term"]]
                   for fw, r in qd["per_framework"].items()]
                  + [["total", qd["total"]["total"], qd["total"]["using_module_terms"], qd["total"]["requirements_with_formalised_query"],
                      qd["total"]["requirements_with_query_using_module_term"]]]), "",
            "### Substitution by DPV, DPV-AI, DPV AI Act, AIRO and VAIR", "",
            table(["Module terms in queries", "Used", "With close, broad or narrow match", "relatedMatch only", "Without counterpart"],
                  [[k, r["used_in_queries"], r["with_counterpart"], r["related_match_only"], r["without_counterpart"]] for k, r in sb["by_kind"].items()]), "",
            table(["Queries", "Count"], [["(i) no module term", sb["queries"]["i_no_module_term"]],
                                         ["(ii) every module term has a counterpart", sb["queries"]["ii_all_with_counterpart"]],
                                         ["(iii) at least one module term without counterpart", sb["queries"]["iii_some_without_counterpart"]]]), "",
            "Queries (iii) by kind of the terms without counterpart: " + ", ".join(f"{k} {v}" for k, v in sb["queries_iii_by_kind_of_missing_terms"].items())
            + f" ({sb['queries_iii_missing_a_property']} miss a property, {sb['queries_iii_missing_a_class']} a class).", "",
            "### Projection", "",
            f"Removing the {pj['triples_removed']} instance triples with a module term as predicate or object keeps {pj['triples_kept']} of "
            f"{pj['instance_triples']}. {pj['queries_answered']} of {pj['queries_total']} queries and {pj['requirements_answered']} of "
            f"{pj['requirements_answered_before']} answered requirements are still answered ("
            + ", ".join(f"{k} {v}" for k, v in pj["requirements_answered_per_framework"].items()) + ").", ""]

    nc, lk, cf, loo = v3["negative_control"], v3["links"], v3["cross_framework"], v3["leave_one_out"]
    ag = lk["agreement_with_own_queries"]
    out += ["## V3: evidence link", "", "### Negative control", "",
            f"Without instance data, {nc['count']} queries return rows: {listing(nc['queries_with_rows'])}.", "",
            "### Links", "",
            table(["Measure", "Value"], [
                ["link triples (aidoc-lex:addressesRequirement)", lk["link_triples"]],
                ["to LEX requirements / to other targets", f"{lk['link_triples_to_lex_requirements']} / "
                 + (", ".join(f"{k} {v}" for k, v in lk["link_triples_to_other_targets"].items()) or "0")],
                ["evidence items (LEX requirements / all targets)", f"{lk['evidence_items']} / {lk['evidence_items_all_targets']}"],
                ["requirements evidenced", f"{lk['requirements_evidenced']} (" + ", ".join(f"{k} {v}" for k, v in lk["requirements_evidenced_per_framework"].items()) + ")"],
                ["requirements without evidence", lk["requirements_without_evidence"]],
                ["links per item: max / median", f"{lk['links_per_item']['max']} / {lk['links_per_item']['median']}"],
                ["links per requirement (links: requirements)", ", ".join(f"{k}: {v}" for k, v in lk["links_per_requirement"].items())],
                ["linked item returned by the requirement's own query", f"{ag['item_returned_by_own_query']} of {ag['links_with_formalised_requirement']}"],
                ["without links: queries answered / requirements answered",
                 f"{lk['without_links']['queries_answered']} / {lk['without_links']['requirements_answered']}"],
            ]), "",
            "Most linked items: " + ", ".join(f"`{e}` {n}" for e, n in lk["links_per_item"]["most_linked"]) + ".", "",
            f"Evidenced but not answered: {listing(lk['evidenced_not_answered'])}.", "",
            f"Answered but not evidenced ({len(lk['answered_not_evidenced'])}): {listing(lk['answered_not_evidenced'])}.", "",
            "Linked item not returned by the requirement's own query: " + (", ".join(f"`{r}` `{e}`" for r, e in ag["item_not_returned"]) or "none") + ".", "",
            f"Deleting all links changes {listing(lk['without_links']['queries_changed'])}; no longer answered: {listing(lk['without_links']['queries_no_longer_answered'])}.", "",
            "### Cross-framework evidence", "", f"Hubs (excluded from the query-based count): {listing(cf['hubs'])}.", ""]
    for key, title in (("from_links", "From links"), ("from_query_results", "From query results")):
        c = cf[key]
        out += [f"{title}: {c['items']} items, {c['items_multi_framework']} of them for two or more frameworks; by number of frameworks: "
                + ", ".join(f"{k}: {v}" for k, v in c["items_by_number_of_frameworks"].items()) + ".", "",
                table([""] + cf["frameworks"], [[a] + [c["matrix"][a][b] for b in cf["frameworks"]] for a in cf["frameworks"]]), ""]
    out += ["### Withdrawal", ""]
    for w in v3["withdrawal"]:
        out += [f"**{w['name']}** (remove {listing(w['remove'])}, {w['triples_removed']} triples): "
                f"requirements losing all evidence {listing(w['requirements_losing_all_evidence'])}; "
                f"requirements whose queries become empty {listing(w['requirements_whose_queries_become_empty'])}; "
                f"{len(w['queries_changed'])} queries change. Expected losses: {listing(w['must_lose'])}; expected to keep: {listing(w['must_keep'])}.", ""]
        for key, label in (("comparison_explicit_evidence", "explicit evidence"), ("comparison_queries", "queries")):
            c = w[key]
            out += [f"- {label}: hits {listing(c['hits'])}, misses {listing(c['misses'])}, unexpected losses {listing(c['unexpected_losses'])}, "
                    f"expected to keep but lost {listing(c['must_keep_lost'])}"]
        out += [""]
    s, sn = loo["support_per_query"], loo["support_per_query_without_hubs"]
    out += ["### Leave-one-out", "",
            f"{loo['individuals']} named individuals; {loo['individuals_affecting_a_query']} change at least one query when removed. "
            f"{loo['queries_reacting']} queries react to at least one removal, {loo['queries_reacting_without_hubs']} without the hubs. "
            f"Queries that react only to hubs: {listing(loo['queries_reacting_only_to_hubs'])}. Queries that do not react: {listing(loo['queries_not_reacting'])}.", "",
            table(["Support per query", "min", "q1", "median", "q3", "max"],
                  [["all individuals"] + [s[k] for k in ("min", "q1", "median", "q3", "max")],
                   ["without hubs"] + [sn[k] for k in ("min", "q1", "median", "q3", "max")]]), "",
            table(["Hub", "Queries changed", "Queries emptied"], [[h, r["queries_changed"], r["queries_emptied"]] for h, r in loo["per_hub"].items()]), "",
            f"Individuals whose removal changes no query: {listing(loo['individuals_affecting_no_query'])}.", ""]
    return "\n".join(out)


if __name__ == "__main__":
    raise SystemExit(main())
