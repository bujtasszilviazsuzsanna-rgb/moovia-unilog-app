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


# ---- Oldal beállítások ----
st.set_page_config(
    page_title="Moovia PDF -> Unilog Excel",
    page_icon="📦",
    layout="centered"
)

st.title("Moovia PDF -> Unilog Excel")
st.caption("Order picking PDF-ek feldolgozasa -> Cikkszam + Mennyiseg -> letoltheto Excel.")


if pdfplumber is None:
    st.error(
        "A pdfplumber csomag nincs telepitve a szerveren.\n\n"
        "A Streamlit Cloud automatikusan telepiti a requirements.txt alapjan.\n"
        "Ha helyi gepen futtatod: pip install pdfplumber"
    )
    st.stop()


# ---- Regexek ----
ORDER_ID_RE = re.compile(r"Order\s+picking:\s*([^\n|]+)", re.IGNORECASE)

# Tétel kezdete Moovia táblázatban tipikusan: "1 V90301" vagy "2 v90046" (de lehet más betű is)
# - sor elején IDX
# - utána Stock ID (betű + 5 szám) -> a betű lehet bármi, a PDF néha furán tördel, ezért \D* megengedett
ITEM_START_RE = re.compile(r"^\s*(\d+)\s+([A-Za-z])\D*(\d{5})(?!\d)")

# Mennyiség minták
PCS_RE = re.compile(r"\b(\d+)\s*pcs\b", re.IGNORECASE)   # pl. "8 pcs" vagy "8pcs"
EQ_NUM_RE = re.compile(r"=\s*(\d+)\b")                   # pl. "= 8" (ha a 'pcs' külön sorban van)


def pdf_to_text(file_bytes: bytes) -> str:
    """PDF -> összefűzött szöveg (összes oldal)."""
    parts = []
    with pdfplumber.open(io.BytesIO(file_bytes)) as pdf:
        for page in pdf.pages:
            parts.append(page.extract_text() or "")
    return "\n".join(parts)


def safe_name(raw: str) -> str:
    s = re.sub(r"[^0-9A-Za-z_\- ]+", "", raw).strip()
    return s.replace(" ", "_") or "ismeretlen"


def extract_order_id(text: str, fallback_name: str) -> str:
    """Order picking: utáni rész -> fájlnév-rész."""
    m = ORDER_ID_RE.search(text)
    if m:
        return safe_name(m.group(1))
    base = fallback_name.rsplit("/", 1)[-1]
    base = base.rsplit(".", 1)[0]
    return safe_name(base)


def normalize_stock_id_to_unilog(num5: str) -> str:
    """
    Egységesítés Uniloghoz:
    - mindegy milyen előtag volt (V/v/egyéb), csak az 5 számjegyet vesszük
    - Excelben: VVV + 5 szám (pl. VVV90006)
    """
    return f"VVV{num5}"


def first_qty_in_chunk(lines: List[str]) -> Optional[int]:
    """
    Egy tételhez tartozó sorblokkban megkeresi a mennyiséget.
    1) első "X pcs"
    2) ha nincs: "= X" + valahol később "pcs" szó (szétszedett tördelés)
    """
    # 1) normál "X pcs"
    for ln in lines:
        m = PCS_RE.search(ln)
        if m:
            return int(m.group(1))

    # 2) szétszedett: "= X" és a blokkban előfordul 'pcs'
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
    Moovia táblázatos PDF-ekhez stabilabb logika:
    - Új tétel, ha a sor elején: IDX + (betű) + 5 szám
    - A mennyiséget a tételhez tartozó sorblokkból vesszük (következő tételig)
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
            # előző tétel lezárása
            flush_current()

            num5 = m.group(3)  # az 5 számjegy
            current_code = normalize_stock_id_to_unilog(num5)
            buffer_lines = [ln]
        else:
            if current_code is not None:
                buffer_lines.append(ln)

    flush_current()
    return items


def items_to_dataframe(items: List[Tuple[str, int]]) -> pd.DataFrame:
    if not items:
        return pd.DataFrame(columns=["Cikkszám", "Mennyiség"])
    df = pd.DataFrame(items, columns=["Cikkszám", "Mennyiség"])
    df = df.groupby("Cikkszám", as_index=False)["Mennyiség"].sum()
    df = df.sort_values("Cikkszám").reset_index(drop=True)
    return df


# ---- Fájlfeltöltés UI ----
uploaded_files = st.file_uploader(
    "PDF-ek feltöltése (több is jelölhető egyszerre)",
    type=["pdf"],
    accept_multiple_files=True,
)

if not uploaded_files:
    st.info("Válaszd ki a Moovia 'Order picking' PDF-eket.")
else:
    outputs: Dict[str, bytes] = {}
    st.write(f"Feldolgozásra kijelölt fájlok száma: {len(uploaded_files)}")
    st.divider()

    for file in uploaded_files:
        raw = file.read()
        text = pdf_to_text(raw)

        order_id = extract_order_id(text, file.name)
        items = parse_items(text)
        df = items_to_dataframe(items)

        st.subheader(f"Fájl: {order_id}")
        st.dataframe(df, use_container_width=True)

        xbuf = io.BytesIO()
        with pd.ExcelWriter(xbuf, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="Kitarolas")
        xbuf.seek(0)

        xlsx_name = f"Order_picking_{order_id}.xlsx"
        outputs[xlsx_name] = xbuf.getvalue()

        st.download_button(
            label=f"Letöltés: {xlsx_name}",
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
            label="Összes Excel ZIP-ben",
            data=zip_buf.getvalue(),
            file_name="Moovia_unilog_excels.zip",
            mime="application/zip",
        )


# ---- Oldalsáv ----
st.sidebar.header("Segítség")
st.sidebar.markdown(
    """
Mit csinál az app?
- A PDF táblázatban megkeresi a Stock ID-kat akkor is, ha az előtag nem egységes (V/v/egyéb betű).
- Az Excelbe viszont egységesen kerül be: VVV + 5 szám (pl. VVV90006).
- A mennyiséget a tétel-blokkból keresi, ezért a sortörések kevésbé zavarják.

Ha mégis kimarad valami:
- általában a PDF tördelése eltér, és akkor finomítunk a mintán.
"""
)
