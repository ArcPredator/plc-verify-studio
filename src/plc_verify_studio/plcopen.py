"""PLCopen XML (TC6 0201) serializer for importing verified IEC 61131-3 ST POUs into CODESYS / TwinCAT / OpenPLC."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from xml.etree import ElementTree as ET

from plc_verify_studio import __version__
from plc_verify_studio.runtime.invariants import eval_ast_expr
from plc_verify_studio.st_compiler.lexer import tokenize_st
from plc_verify_studio.st_compiler.parser import Expr, ProgramUnit

PLCOPEN_NS = "http://www.plcopen.org/xml/tc6_0201"
XHTML_NS = "http://www.w3.org/1999/xhtml"


def _format_initial_value(expr: Expr | None, data_type: str) -> str | None:
    """Serialize any constant ST declaration initial expression into a PLCopen TC6 simpleValue string."""
    if expr is None:
        return None
    try:
        val = eval_ast_expr(expr, {})
    except (KeyError, ValueError, ZeroDivisionError, TypeError):
        return None
    if data_type == "BOOL":
        return "TRUE" if bool(val) else "FALSE"
    if data_type == "TIME":
        ms = int(round(val))
        return f"-T#{abs(ms)}ms" if ms < 0 else f"T#{ms}ms"
    if data_type in ("REAL", "LREAL"):
        return str(float(val))
    return str(int(val))


def _extract_pure_st_body(st_source: str) -> str:
    """Extract pure ST executable statements using lexer token offsets (immune to inline/block comments)."""
    tokens = tokenize_st(st_source)
    body_start = 0
    body_end = len(st_source)
    saw_end_var = False

    for idx, tok in enumerate(tokens):
        if tok.kind == "KEYWORD" and tok.value == "END_VAR":
            body_start = tok.end
            saw_end_var = True
        elif tok.kind == "KEYWORD" and tok.value in ("END_PROGRAM", "END_FUNCTION_BLOCK"):
            body_end = tok.start
            break
        elif not saw_end_var and tok.kind == "KEYWORD" and tok.value in ("PROGRAM", "FUNCTION_BLOCK"):
            # Fallback if POU has zero VAR blocks: start right after program name token
            if idx + 1 < len(tokens):
                body_start = tokens[idx + 1].end

    return st_source[body_start:body_end].strip()


def export_plcopen_xml(ast: ProgramUnit, st_body_source: str, out_path: Path) -> Path:
    """Generate a TC6 0201 XSD-structured PLCopen XML project preserving all variable initialValues."""
    ET.register_namespace("", PLCOPEN_NS)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")

    project = ET.Element(f"{{{PLCOPEN_NS}}}project")
    ET.SubElement(
        project,
        f"{{{PLCOPEN_NS}}}fileHeader",
        attrib={
            "companyName": "plc-verify-studio",
            "productName": "plc-verify-studio",
            "productVersion": __version__,
            "creationDateTime": now,
        },
    )
    content_header = ET.SubElement(
        project,
        f"{{{PLCOPEN_NS}}}contentHeader",
        attrib={"name": ast.name, "modificationDateTime": now},
    )
    # Required by tc6_xml_v201.xsd: coordinateInfo inside contentHeader
    coord = ET.SubElement(content_header, f"{{{PLCOPEN_NS}}}coordinateInfo")
    for lang_tag in ("fbd", "ld", "sfc"):
        lang_el = ET.SubElement(coord, f"{{{PLCOPEN_NS}}}{lang_tag}")
        ET.SubElement(lang_el, f"{{{PLCOPEN_NS}}}scaling", attrib={"x": "1", "y": "1"})

    types_el = ET.SubElement(project, f"{{{PLCOPEN_NS}}}types")
    ET.SubElement(types_el, f"{{{PLCOPEN_NS}}}dataTypes")
    pous_el = ET.SubElement(types_el, f"{{{PLCOPEN_NS}}}pous")

    pou_type = "program" if ast.unit_kind == "PROGRAM" else "functionBlock"
    pou = ET.SubElement(pous_el, f"{{{PLCOPEN_NS}}}pou", attrib={"name": ast.name, "pouType": pou_type})
    iface = ET.SubElement(pou, f"{{{PLCOPEN_NS}}}interface")

    section_map = {
        "VAR_INPUT": "inputVars",
        "VAR_OUTPUT": "outputVars",
        "VAR_IN_OUT": "inOutVars",
        "VAR": "localVars",
    }
    for sec_key, tag_name in section_map.items():
        sec_decls = [d for d in ast.declarations if d.section == sec_key]
        if not sec_decls:
            continue
        sec_el = ET.SubElement(iface, f"{{{PLCOPEN_NS}}}{tag_name}")
        for d in sec_decls:
            v_el = ET.SubElement(sec_el, f"{{{PLCOPEN_NS}}}variable", attrib={"name": d.name})
            t_el = ET.SubElement(v_el, f"{{{PLCOPEN_NS}}}type")
            if d.data_type in ("BOOL", "INT", "DINT", "REAL", "LREAL", "TIME"):
                ET.SubElement(t_el, f"{{{PLCOPEN_NS}}}{d.data_type}")
            else:
                ET.SubElement(t_el, f"{{{PLCOPEN_NS}}}derived", attrib={"name": d.data_type})
            # Preserve safety-critical initial values (e.g. In_EStop_NC := TRUE, In_Overload_NC := TRUE!)
            init_str = _format_initial_value(d.initial_expr, d.data_type)
            if init_str is not None:
                init_el = ET.SubElement(v_el, f"{{{PLCOPEN_NS}}}initialValue")
                ET.SubElement(init_el, f"{{{PLCOPEN_NS}}}simpleValue", attrib={"value": init_str})

    pure_body = _extract_pure_st_body(st_body_source)

    body_el = ET.SubElement(pou, f"{{{PLCOPEN_NS}}}body")
    st_el = ET.SubElement(body_el, f"{{{PLCOPEN_NS}}}ST")
    # tc6_xml_v201.xsd / CODESYS / TwinCAT / OpenPLC canonical <xhtml xmlns="http://www.w3.org/1999/xhtml">
    xhtml_el = ET.SubElement(st_el, "xhtml", attrib={"xmlns": XHTML_NS})
    xhtml_el.text = pure_body

    # Required by tc6_xml_v201.xsd: <instances><configurations/></instances>
    instances_el = ET.SubElement(project, f"{{{PLCOPEN_NS}}}instances")
    ET.SubElement(instances_el, f"{{{PLCOPEN_NS}}}configurations")

    ET.indent(project, space="  ")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    xml_bytes = ET.tostring(project, encoding="utf-8", xml_declaration=True)
    out_path.write_bytes(xml_bytes)
    return out_path
