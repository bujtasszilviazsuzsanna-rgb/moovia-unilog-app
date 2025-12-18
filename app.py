import io
import re
import zipfile
from typing import List, Tuple, Dict, Optional

import pandas as pd
import streamlit as st

try:
    import pdfplumber
except ImportError:
    pdfplumber = None


st.set_page_config(
    page_title="Moovia PDF -> Unilog Excel",
    page_icon="📦",
    layout="centered",
)

st.title("Moovia PDF -> Unilog Excel")
st.caption("Order picking PDF-ek feldolgozasa -> Cikkszam + Mennyiseg -> letoltheto Excel.")


if pdfplumber is None:
    st.error(
        "A pdfplumber csomag nincs telepitve.\n\n"
        "Streamlit Cloudon a requirements.txt alapjan telepul.\n"
        "Helyben: pip install pdfplumber"
    )
    st.stop()


# --- Regexek ---
ORDER_ID_RE = re.compile(r"Order\s+picking:\s*([^\n|]+)", re.IGNORECASE)

# Moovia táblázat sora jellemzően: "1 V90003" vagy "7 v90092"
ITEM_START_RE = re.compile(r"^\s*(\d+)\s+([vV])\D*(\d{5})\b")

# "4 pcs" (szóközzel vagy sortöréssel jöhet össze a pdfplumberben)
PCS_RE = re.compile(r"\b(\d+)\s*pcs\b", re.IGNORECASE)

# Olyan esetekhez, amikor a pdf így tör: "= 4" majd következő sorban "pcs"
EQ_NUM_RE = re.compile(r"=\s*(\d+)\b")


def pdf_to_text(file_bytes: bytes) -> str:
    parts = []
    with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
        for page in pdf.pages:
            parts.append(page.extract_text() or "")
    return "\n".join(parts)


def safe_name(raw: str) -> str:
    s = re.sub(r"[^0-9A-Za-z_\- ]+", "", raw).strip()
    return s.replace(" ", "_") or "ismeretlen"


def extract_order_id(text: str, fallback_name: str) -> str:
    m = ORDER_ID_RE.search(text)
    if m:
        return safe_name(m.group(1))
    base = fallback_name.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return safe_name(base)


def first_qty_in_chunk(lines: List[str]) -> Optional[int]:
    """
    Egy tételhez tartozó sorblokkban megkeresi az első értelmes mennyiséget.
    Prioritás:
      1) első "X pcs"
      2) ha nincs, akkor "= X" + később "pcs" (szétszedett sor)
    """
    # 1) normál "X pcs"
    for ln in lines:
        m = PCS_RE.search(ln)
        if m:
            return int(m.group(1))

    # 2) szétszedett: "= X" + későbbi sorban "pcs"
    candidate = None
    saw_pcs_word = False
    for ln in lines:
        if re.search(r"\bpcs\b", ln, re.IGNORECASE):
            saw_pcs_word = True
        m = EQ_NUM_RE.search(ln)
        if m and candidate is None:
            candidate = int(m.group(1))
    if candidate is not None and saw_pcs_word:
        return candidate

    return None


def parse_items(text: str) -> List[Tuple[str, int]]:
    """
    Moovia 'Detailed Items list' táblázatokhoz:
    - Új tétel, ha a sor elején: IDX + (V/v) + 5 szám
    - A mennyiséget a tételhez tartozó sorblokkból szedi ki (következő tételig)
    """
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    items: List[Tuple[str, int]] = []

    current_code: Optional[str] = None
    buffer_lines: List[str] = []

    def flush_current():
        nonlocal current_code, buffer_lines, items
        if current_code is None:
            return
        qty = first_qty_in_chunk(buffer_lines)
        if qty is not None:
            items.append((current_code, qty))
        current_code = None
        buffer_lines = []

    for ln in lines:
        m = ITEM_START_RE.match(ln)
        if m:
            # új tétel kezdődik -> előzőt lezárjuk
            flush_current()
            code_num = m.group(3)
            current_code = "V" + code_num
            buffer_lines = [ln]
        else:
            if current_code is not None:
                buffer_lines.append(ln)

    flush_current()
    return items


def items_to_dataframe(items: List[Tuple[str, int]]) -> pd.DataFrame:
    if not items:
        return pd.DataFrame(columns=["Cikkszam", "Mennyiseg"])
    df = pd.DataFrame(items, columns=["Cikkszam", "Mennyiseg"])
    df = df.groupby("Cikkszam", as_index=False)["Mennyiseg"].sum()
    df = df.sort_values("Cikkszam").reset_index(drop=True)
    return df


uploaded_files = st.file_uploader(
    "PDF-ek feltoltese (tobb is kijelolheto egyszerre)",
    type=["pdf"],
    accept_multiple_files=True,
)

if not uploaded_files:
    st.info("Valaszd ki a Moovia 'Order picking' PDF-eket.")
else:
    outputs: Dict[str, bytes] = {}
    st.write(f"Feldolgozasra kijelolt fajlok szama: {len(uploaded_files)}")
    st.divider()

    for file in uploaded_files:
        raw = file.read()
        text = pdf_to_text(raw)

        order_id = extract_order_id(text, file.name)
        items = parse_items(text)
        df = items_to_dataframe(items)

        st.subheader(f"Fajl: {order_id}")
        st.dataframe(df, use_container_width=True)

        xbuf = io.BytesIO()
        with pd.ExcelWriter(xbuf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="Kitarolas")
        xbuf.seek(0)

        xlsx_name = f"Order_picking_{order_id}.xlsx"
        outputs[xlsx_name] = xbuf.getvalue()

        st.download_button(
            label=f"Letoltes: {xlsx_name}",
            data=outputs[xlsx_name],
            file_name=xlsx_name,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    if outputs:
        st.divider()
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, content in outputs.items():
                zf.writestr(name, content)
        zip_buf.seek(0)

        st.download_button(
            label="Osszes Excel ZIP-ben",
            data=zip_buf.getvalue(),
            file_name="Moovia_unilog_excels.zip",
            mime="application/zip",
        )

st.sidebar.header("Segitseg")
st.sidebar.markdown(
    """
Hasznalat:
1. PDF-ek feltoltese
2. Cikkszam: Vxxxxx (kis v is jo)
3. Mennyiseg: X pcs (akkor is, ha sortores van)
4. Letoltes Excelben vagy ZIP-ben
"""
)
