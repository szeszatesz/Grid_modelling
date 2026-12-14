from __future__ import annotations
from dataclasses import asdict, is_dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from copy import copy
import math
import os
import numpy as np
import pandas as pd
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from .violations import reference_map, case_key

_GRID_HEADERS = {"n":"N", "n_on":"N_on", "p_inst_mw":"P_inst [MW]", "q_min_mvar":"Q_min [MVAr]",
    "q_max_mvar":"Q_max [MVAr]", "s_inst_mva":"S_inst [MVA]", "p_op_mw":"P_op [MW]",
    "q_op_mvar":"Q_op [MVAr]", "s_op_mva":"S_op [MVA]", "p_charge_mw":"P_charge [MW]", "p_discharge_mw":"P_discharge [MW]"}
_VCOLS = ["case_id", "kind", "element_type", "element_index", "element_name", "value", "limit",
    "base_value", "post_value", "delta_value", "delta_percent", "pre_existing", "contingency_significant",
    "reference_post_value", "post_loading_without_project", "post_loading_with_project", "project_loading_delta_pp",
    "project_value_delta", "project_worsening", "project_impact_tolerance", "project_impact_units",
    "background_contingency_violation", "project_worsens_violation", "significant", "blocking_reason",
    "evaluated_at_mw", "bottleneck", "message"]


def _name(net, table, idx):
    if table in net and idx in net[table].index and "name" in net[table]:
        return net[table].at[idx, "name"]
    return None


def _finite(x):
    if isinstance(x, (float, np.floating)):
        return float(x) if math.isfinite(float(x)) else None
    if isinstance(x, np.integer): return int(x)
    if isinstance(x, np.bool_): return bool(x)
    return x


def _object_dict(obj):
    return asdict(obj) if is_dataclass(obj) else vars(obj).copy()


def _flatten_parameters(value, prefix=""):
    if isinstance(value, dict):
        if not value: return [{"parameter":prefix, "value":"{}", "type":"dict"}]
        return [r for k,v in value.items() for r in _flatten_parameters(v, f"{prefix}.{k}" if prefix else str(k))]
    if isinstance(value, (list, tuple, set)):
        seq = sorted(value,key=str) if isinstance(value,set) else value
        if not seq: return [{"parameter":prefix, "value":"[]", "type":type(value).__name__}]
        return [r for i,v in enumerate(seq) for r in _flatten_parameters(v, f"{prefix}[{i}]")]
    if is_dataclass(value): value = repr(value)
    return [{"parameter":prefix, "value":_finite(value), "type":type(value).__name__}]


def _violation_rows(net, violations, *, evaluated_at_mw=None, bottleneck=None):
    rows = []
    for v in violations:
        row = _object_dict(v)
        row.update(element_name=_name(net, v.element_type, v.element_index), evaluated_at_mw=evaluated_at_mw,
                   bottleneck=v.significant if bottleneck is None else bottleneck)
        row.update(post_loading_without_project=v.reference_post_value if v.kind=="overload" else None,
                   post_loading_with_project=v.value if v.kind=="overload" else None,
                   project_loading_delta_pp=v.project_value_delta if v.kind=="overload" else None)
        rows.append(row)
    return rows


def _result_rows(net, results, references=None):
    refs = {(r.outage.element_type,r.outage.index):r for r in references or []}
    cases, buses, branches = [], [], []
    for r in results:
        ref = refs.get(case_key(r))
        ident = dict(case_id=r.outage.case_id, outage_type=r.outage.element_type, outage_index=r.outage.index)
        cases.append(dict(ident, outage_name=r.outage.name, converged=r.converged,
            base_target_vm_pu=r.base_v_target_pu, post_target_vm_pu=r.post_v_target_pu,
            target_delta_vm_pu=r.voltage_change_pu, error=r.error))
        for idx in sorted(set(r.base.bus_vm_pu)|set(r.post.bus_vm_pu), key=str):
            base,post = r.base.bus_vm_pu.get(idx),r.post.bus_vm_pu.get(idx)
            no = None if ref is None else ref.post.bus_vm_pu.get(idx)
            buses.append(dict(ident, bus_index=idx,bus_name=_name(net,"bus",idx),vn_kv=net.bus.at[idx,"vn_kv"],
                base_vm_pu=base,post_vm_pu=post,delta_vm_pu=None if base is None or post is None else post-base,
                reference_post_vm_pu=no, project_voltage_delta_pu=None if no is None or post is None else post-no))
        for table,attr in (("line","line_loading_percent"),("trafo","trafo_loading_percent"),("trafo3w","trafo3w_loading_percent")):
            bv,pv=getattr(r.base,attr),getattr(r.post,attr)
            rv={} if ref is None else getattr(ref.post,attr)
            for idx in sorted(set(bv)|set(pv),key=str):
                base,post,no=bv.get(idx),pv.get(idx),rv.get(idx)
                branches.append(dict(ident,element_type=table,element_index=idx,element_name=_name(net,table,idx),
                    base_loading_percent=base,post_loading_percent=post,
                    delta_loading_percent=None if base is None or post is None else post-base,
                    post_loading_without_project=no,post_loading_with_project=post,
                    project_loading_delta_pp=None if no is None or post is None else post-no))
    return cases,buses,branches


def _write_chunked(writer, frame, name):
    names=[]
    for part,start in enumerate(range(0,max(1,len(frame)),1_000_000)):
        sheet=name if part==0 else f"{name[:26]} {part+1}"
        frame.iloc[start:start+1_000_000].to_excel(writer,sheet_name=sheet,index=False)
        names.append(sheet)
    return names


def _format_workbook(writer,names):
    for name in names:
        ws=writer.book[name];ws.freeze_panes="A2";ws.auto_filter.ref=ws.dimensions
        for cell in ws[1]:
            cell.fill=PatternFill("solid",fgColor="1F4E78");cell.font=Font(color="FFFFFF",bold=True)
        for cells in ws.iter_cols(max_row=min(ws.max_row,200)):
            ws.column_dimensions[get_column_letter(cells[0].column)].width=min(45,max(12,max(len(str(c.value or "")) for c in cells)+2))


def _decision_colours(ws):
    # Final decisions depend on a solved no-project reference; use final significant,
    # NOT the old outage-only Excel rule. Changing tolerances requires a re-run.
    from openpyxl.formatting.rule import FormulaRule
    headers={c.value:c.column for c in ws[1]}
    if "significant" not in headers or ws.max_row<2: return
    col=get_column_letter(headers["significant"])
    area=f"A2:{get_column_letter(ws.max_column)}{ws.max_row}"
    ws.conditional_formatting.add(area,FormulaRule(formula=[f'${col}2=TRUE'],fill=PatternFill("solid",fgColor="FF5050")))
    ws.conditional_formatting.add(area,FormulaRule(formula=[f'${col}2=FALSE'],fill=PatternFill("solid",fgColor="FFFF00")))


def write_report(path,net,results,violations,*,metadata=None,study_parameters=None,grid_power_tables=None,
                 scaling_audit=None,capacity_search=None,scope_table=None,violation_change_threshold_percent=0.5):
    """Atomic report; all supported branches are monitored irrespective of Scope.

    Branch base/post retain their N-0/N-1 meanings at the selected project size.
    Additional columns compare same-contingency values without/with the project.
    Yellow/red now reflects final capacity significance, not just outage change.
    """
    path=Path(path).expanduser().with_suffix(".xlsx");path.parent.mkdir(parents=True,exist_ok=True)
    results=list(results);violations=list(violations)
    refs=getattr(capacity_search,"reference_results",[])
    cases,buses,branches=_result_rows(net,results,refs)
    best=getattr(capacity_search,"best_mw",(metadata or {}).get("max_capacity_mw"))
    rows=_violation_rows(net,violations,evaluated_at_mw=best)
    meta=dict(metadata or {})
    # Older study.py accidentally put the scope DataFrame in metadata.
    legacy_scope=meta.pop("scope_table",None)
    if scope_table is None and isinstance(legacy_scope,pd.DataFrame): scope_table=legacy_scope
    meta.update(case_count_written=len(results),bus_result_rows=len(buses),branch_result_rows=len(branches),
                violation_change_threshold_percent=violation_change_threshold_percent,
                report_status="OK" if results else "NO_CASES",
                capacity_interpretation="Incremental project assessment is not a certificate of background N-1 compliance")
    bottleneck=[]
    if capacity_search is not None:
        s=capacity_search
        if s.limiting_mw is not None and s.limiting_mw!=s.best_mw:
            rows+=_violation_rows(net,s.blocking_at_limit,evaluated_at_mw=s.limiting_mw,bottleneck=True)
        for i,row in enumerate(_violation_rows(net,s.blocking_at_limit,evaluated_at_mw=s.limiting_mw,bottleneck=True),1):
            # All entries in this bracket may bind. Do not rank using a physical-limit
            # interpolation that ignores the new incremental-impact gate.
            bottleneck.append(dict(row,rank=i,best_mw=s.best_mw,limiting_mw=s.limiting_mw,
                                   ranking_note="Unranked blocking set at smallest tested infeasible capacity"))
        meta.update(capacity_best_mw=s.best_mw,capacity_limiting_trial_mw=s.limiting_mw,
            capacity_blocking_violations=len(s.blocking_at_limit),capacity_search_status=s.status,
            capacity_assessment_mode=s.assessment_mode,background_violation_count=len(s.background_violations))
    meta['violation_count_written']=len(rows)
    grids=[]
    for name,table in (grid_power_tables or {}).items():
        flat=table.rename(columns=_GRID_HEADERS).reset_index();flat.insert(0,"power_table",name);grids.append(flat)
    sheets={"Study":pd.DataFrame([meta]),"Parameters":pd.DataFrame(_flatten_parameters(study_parameters or {})),
        "Grid":pd.concat(grids,ignore_index=True,sort=False) if grids else pd.DataFrame(columns=["power_table"]),
        "Cases":pd.DataFrame(cases,columns=["case_id","outage_type","outage_index","outage_name","converged","base_target_vm_pu","post_target_vm_pu","target_delta_vm_pu","error"]),
        "Violations":pd.DataFrame(rows,columns=_VCOLS),
        "Branch results":pd.DataFrame(branches),"Bus results":pd.DataFrame(buses)}
    if scope_table is not None: sheets["Scope"]=scope_table
    if capacity_search is not None:
        sheets["Bottleneck"]=pd.DataFrame(bottleneck,columns=_VCOLS+["rank","best_mw","limiting_mw","ranking_note"])
        sheets["Capacity search"]=pd.DataFrame(capacity_search.trials)
        bg=_violation_rows(net,capacity_search.background_violations,evaluated_at_mw=0,bottleneck=False)
        for row in bg:
            row['significant']=False
            row['blocking_reason']='background_reference_only'
            row['background_contingency_violation']=True
            row['reference_post_value']=row['value']
            if row['kind']=='overload': row['post_loading_without_project']=row['value']
        sheets["Background violations"]=pd.DataFrame(bg,columns=_VCOLS)
    if scaling_audit is not None:sheets["Scaling audit"]=scaling_audit
    with NamedTemporaryFile(dir=path.parent,suffix=".xlsx",delete=False) as tmp: temp=Path(tmp.name)
    try:
        with pd.ExcelWriter(temp,engine="openpyxl") as writer:
            names=[]
            for name,frame in sheets.items():
                names+=_write_chunked(writer,frame.map(_finite),name)
            _format_workbook(writer,names)
            for name in names:
                if name.startswith(("Violations","Bottleneck","Background violations")):
                    _decision_colours(writer.book[name])
        os.replace(temp,path)
    except BaseException:
        temp.unlink(missing_ok=True);raise
    return path
