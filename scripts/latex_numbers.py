#!/usr/bin/env python3
"""Write the figures of reports/validation.json as LaTeX macros, one \\newcommand per figure.

The paper on the module takes every number of its evaluation from this file, so that the
numbers in the text can be traced to the validation report and regenerated with it.

  make validation                              # writes reports/validation.json
  python3 scripts/latex_numbers.py                   # writes reports/numbers.tex
  python3 scripts/latex_numbers.py --out ../paper/numbers.tex

The version macro is the owl:versionInfo of the module.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

from common import MODULE_TTL, REPORTS

ARTICLES = [("9", "Risk management system"), ("10", "Data and data governance"),
            ("11", "Technical documentation"), ("12", "Record-keeping"),
            ("13", "Transparency"), ("14", "Human oversight"),
            ("15", "Accuracy, robustness, cybersecurity"), ("16", "Obligations of providers"),
            ("17", "Quality management system"), ("72", "Post-market monitoring"),
            ("73", "Serious incidents")]
FRAMEWORKS = [("ALTAI", "ALTAI", "Seven requirement areas"), ("OECD", "OECD", "Principles 1.1 to 1.5"),
              ("GenderD32", "D3.2", "Gender requirements")]
FW_SHORT = {"AIAct": "AIAct", "ALTAI": "ALTAI", "OECD": "OECD", "GenderD32": "Gender"}


def pct(a, b):
    return f"{round(100 * a / b)}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--json", default=str(REPORTS / "validation.json"))
    ap.add_argument("--out", default=str(REPORTS / "numbers.tex"))
    args = ap.parse_args()

    source = pathlib.Path(args.json)
    if not source.exists():
        raise SystemExit(f"ERROR: {source} not found; run make validation first")
    rep = json.loads(source.read_text(encoding="utf-8"))
    version = re.search(r'owl:versionInfo "([\d.]+)"', MODULE_TTL.read_text(encoding="utf-8")).group(1)
    m = {}  # macro name -> value

    req, mod, q = rep["requirements"], rep["module"], rep["queries"]
    tot = req["total"]
    m["lexversion"] = version
    m["lexdescribe"] = rep["meta"]["git_describe"]
    # requirements graph
    m["NReq"] = tot["requirements"]
    for fw, short in FW_SHORT.items():
        m[f"NReq{short}"] = req["per_framework"][fw]["requirements"]
    m["NCQ"] = tot["competency_questions"]
    m["NCQUnformal"] = tot["competency_questions"] - tot["formalised_questions"]
    m["NQueries"] = q["total"]
    m["NCQPct"] = pct(tot["formalised_questions"], tot["competency_questions"])
    m["NExpEvidence"] = req["expected_evidence_literals"]
    # module
    m["NClasses"], m["NObjProps"], m["NDataProps"] = mod["classes"], mod["object_properties"], mod["datatype_properties"]
    m["NProps"] = mod["object_properties"] + mod["datatype_properties"]
    m["NSchemes"], m["NConcepts"], m["NTerms"] = mod["concept_schemes"], mod["concepts"], mod["terms_total"]
    m["NTermsInQueries"] = mod["terms_in_queries"]
    m["NTermsNoQuery"] = mod["terms_total"] - mod["terms_in_queries"]
    m["NAttachStmts"] = mod["core_attachment"]["statements"]
    m["NAttachCore"] = mod["core_attachment"]["distinct_core_terms"]
    # consolidation and alignments
    tm = rep["term_mapping"]
    m["NProposals"], m["NRationale"] = tm["rows"], tm["with_rationale"]
    for key, name in [("merge", "NMerge"), ("reuse", "NReuse"), ("core", "NCore"), ("lex", "NMint"),
                      ("skos", "NSkos"), ("out", "NOut")]:
        m[name] = tm["per_decision"][key]
    al = rep["alignments"]
    m["NAlign"] = al["total"]
    for key, name in [("skos:closeMatch", "NAlignClose"), ("skos:relatedMatch", "NAlignRelated"),
                      ("skos:broadMatch", "NAlignBroad"), ("skos:narrowMatch", "NAlignNarrow")]:
        m[name] = al["by_predicate"].get(key, 0)
    # funnel
    fun = rep["funnel"]["total"]
    m["NIntegrated"] = fun["answered"]
    m["NNotIntegrated"] = fun["requirements"] - fun["answered"]
    m["NWithCQ"] = fun["with competency question"]
    m["ISR"] = f"{rep['funnel']['rate']:.3f}"
    # example and query results
    ex = rep["example"]
    m["NExTriples"] = ex["triples"]
    m["NExIndividuals"], m["NExClasses"] = ex["named_individuals"], ex["classes_instantiated"]
    m["NLexClassesInst"] = ex["module_classes_instantiated"]
    m["NRows"] = q["rows_total"]
    hist = {int(k): v for k, v in q["rows_per_query"]["histogram"].items()}
    m["NQueriesOneRow"] = hist.get(1, 0)
    # selection of the formalised question
    sel = rep["selection"]
    m["NSelFirst"] = sel["position_of_formalised_question"].get("cq1", 0)
    m["NSelSecond"] = sel["position_of_formalised_question"].get("cq2", 0)
    for kind, short in [("formalised", "Formal"), ("not_formalised", "Unformal")]:
        for word in ("What", "How"):
            m[f"Pct{word}{short}"] = f"{round(100 * sel['first_word'][kind]['share'][word])}"
    # V2
    v2 = rep["v2"]
    dep = v2["query_term_dependency"]["total"]
    m["NQModule"], m["NQNoModule"] = dep["using_module_terms"], dep["using_no_module_term"]
    m["NReqQModule"] = dep["requirements_with_query_using_module_term"]
    sub = v2["substitution"]
    m["NModTermsInQ"] = sub["module_terms_in_queries"]
    for kind, short in [("class", "Class"), ("property", "Prop"), ("concept", "Concept")]:
        k = sub["by_kind"][kind]
        m[f"NSub{short}Used"], m[f"NSub{short}With"] = k["used_in_queries"], k["with_counterpart"]
        m[f"NSub{short}Related"], m[f"NSub{short}Without"] = k["related_match_only"], k["without_counterpart"]
    sq = sub["queries"]
    m["NQAllCounterpart"], m["NQSomeWithout"] = sq["ii_all_with_counterpart"], sq["iii_some_without_counterpart"]
    m["NQMissProp"], m["NQMissClass"] = sub["queries_iii_missing_a_property"], sub["queries_iii_missing_a_class"]
    pr = v2["projection"]
    m["NProjKept"], m["NProjQueries"], m["NProjReq"] = pr["triples_kept"], pr["queries_answered"], pr["requirements_answered"]
    uc = rep["usesterm_consistency"]
    m["NUsesMismatch"], m["NUsesNoShared"] = uc["with_query_term_not_in_uses_term"], uc["sharing_no_term"]
    # V3
    m["NNegControl"] = rep["v3"]["negative_control"]["count"]
    ln = rep["v3"]["links"]
    m["NLinks"], m["NItems"], m["NEvid"] = ln["link_triples"], ln["evidence_items"], ln["requirements_evidenced"]
    m["NAnsNotEvid"] = len(ln["answered_not_evidenced"])
    m["NLinksPerItemMax"] = ln["links_per_item"]["max"]
    ag = ln["agreement_with_own_queries"]
    m["NAgree"], m["NAgreeOf"] = ag["item_returned_by_own_query"], ag["links_with_formalised_requirement"]
    m["NNoLinkQueries"] = ln["without_links"]["queries_answered"]
    m["NQueriesUseLink"] = len(ln["without_links"]["queries_changed"])
    m["NCrossLinks"] = rep["v3"]["cross_framework"]["from_links"]["items_multi_framework"]
    loo = rep["v3"]["leave_one_out"]
    m["NLooReact"], m["NLooReactNoHub"] = loo["queries_reacting"], loo["queries_reacting_without_hubs"]
    m["LooMedian"] = f"{loo['support_per_query']['median']:g}"
    m["LooMedianNoHub"] = f"{loo['support_per_query_without_hubs']['median']:g}"
    m["LooQthreeNoHub"] = f"{loo['support_per_query_without_hubs']['q3']:g}"
    m["LooMax"] = loo["support_per_query"]["max"]
    m["NLooIndAffect"] = loo["individuals_affecting_a_query"]
    hub = loo["per_hub"]["ex:TalentScreen"]
    m["NHubSystemChanged"], m["NHubSystemEmptied"] = hub["queries_changed"], hub["queries_emptied"]

    # rows of the scope table
    rows = []
    for i, (art, topic) in enumerate(ARTICLES):
        a = rep["requirements"]["aiact_per_article"][f"Article {art}"]
        rows.append(f"{'AI Act' if i == 0 else ''} & Art. {art} {topic} & {a['requirements']} & {a['competency_questions']} & "
                    f"{a['formalised_questions']} & {a['answered']} & {a['evidenced']} \\\\")
    rows.append("\\midrule")
    for fw, label, topic in FRAMEWORKS:
        a = rep["requirements"]["per_framework"][fw]
        rows.append(f"{label} & {topic} & {a['requirements']} & {a['competency_questions']} & {a['formalised_questions']} & "
                    f"{a['answered']} & {a['evidenced']} \\\\")
    rows.append("\\midrule")
    rows.append(f"Total & & {tot['requirements']} & {tot['competency_questions']} & {tot['formalised_questions']} & "
                f"{tot['answered']} & {tot['evidenced']} \\\\")

    # cross-framework evidence
    cf = rep["v3"]["cross_framework"]["from_links"]
    m["NCrossThree"] = cf["items_by_number_of_frameworks"].get("3", 0)
    for a, b, name in [("AIAct", "ALTAI", "ActAltai"), ("AIAct", "OECD", "ActOecd"), ("AIAct", "GenderD32", "ActGender"),
                       ("ALTAI", "OECD", "AltaiOecd"), ("ALTAI", "GenderD32", "AltaiGender"), ("OECD", "GenderD32", "OecdGender")]:
        m[f"NCross{name}"] = cf["matrix"][a][b]

    # withdrawal scenarios; the expectations were fixed before the links of the example were completed
    wrows, hits, expected, kept, keep_expected, other = [], 0, 0, 0, 0, 0
    for s in rep["v3"]["withdrawal"]:
        ce = s["comparison_explicit_evidence"]
        h, e = len(ce["hits"]), len(s["must_lose"])
        k, ke = len(s["must_keep"]) - len(ce["must_keep_lost"]), len(s["must_keep"])
        hits, expected, kept, keep_expected = hits + h, expected + e, kept + k, keep_expected + ke
        other += len(set(ce["unexpected_losses"]) - set(ce["must_keep_lost"]))
        wrows.append(f"{s['name'].capitalize()} & {h} of {e} & {k} of {ke} & {len(s['queries_become_empty'])} \\\\")
    m["NWdHits"], m["NWdExpected"], m["NWdKept"], m["NWdKeepExpected"], m["NWdOther"] = hits, expected, kept, keep_expected, other

    out = ["% Generated by scripts/latex_numbers.py of the AIDOC-AP LEX repository from reports/validation.json. Do not edit by hand.",
           f"% repository state: {rep['meta']['git_describe']}, {rep['meta']['date']}"]
    for name, value in m.items():
        out.append(f"\\newcommand{{\\{name}}}{{{value}}}")
    out.append("\\newcommand{\\ScopeRows}{%\n" + "\n".join(rows) + "\n}")
    out.append("\\newcommand{\\WithdrawalRows}{%\n" + "\n".join(wrows) + "\n}")
    target = pathlib.Path(args.out)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"wrote {target}: {len(m)} macros, {len(rows)} scope rows, {len(wrows)} scenario rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
