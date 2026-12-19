import io, json, json_repair, hashlib
import pandas as pd
import pdfplumber, pytesseract
import streamlit as st
from docx import Document
from groq import Groq

st.set_page_config(page_title="Tender AI", layout="wide")

def ptext(p, ocr): t = p.extract_text() or ""; return t if len(t.strip()) > 30 or not ocr or p.page_number > 60 else pytesseract.image_to_string(p.to_image(resolution=150).original)

@st.cache_data(show_spinner="Reading PDF (scanned pages are slower)...")
def read(b, ocr): pdf = pdfplumber.open(io.BytesIO(b)); return [{"page": p.page_number, "text": ptext(p, ocr)} for p in pdf.pages]

@st.cache_data(show_spinner=False)
def ask(prompt, model, temp=0.0): x = json_repair.loads(client.chat.completions.create(model=model, messages=[{"role": "user", "content": prompt}], response_format={"type": "json_object"}, temperature=temp).choices[0].message.content); return x if isinstance(x, dict) else {}

@st.cache_data(show_spinner="Finding price tables...")
def boq(b, nums): return pd.DataFrame([[n] + [c or "" for c in row] for n in nums for t in pdfplumber.open(io.BytesIO(b)).pages[n-1].extract_tables() for row in t if row])

def first(maps, key): return next((m.get(key) for m in maps if m.get(key)), None)
def merge(maps, key): d = {}; [d.setdefault((str(x.get("requirement") or x.get("clause")) if isinstance(x, dict) else str(x)).lower()[:80], x) for m in maps for x in (m.get(key) or [])]; return list(d.values())

st.title("Tender & Technical Proposal Builder")
st.caption("Works for goods, works, services and consultancy tenders in any sector. Each tender PDF is analysed separately. Each user needs their own free Groq API key from console.groq.com. Your key is used only in your session and is not stored.")
api_key = st.text_input("Groq API key", type="password")
if not api_key: st.stop()
client = Groq(api_key=api_key, max_retries=8)

default_profile = "\n".join(["Years of experience: 8", "Average annual turnover: PKR 250 million", "Registrations: FBR (NTN), SECP, PEC", "Certifications: ISO 9001", "Similar projects completed: 6", "Key equipment and staff: excavators, drilling rigs, dump trucks, 12 engineers", "Blacklisted: No"])
cp = st.expander("Settings and company profile (edit before analysing)", expanded=True)
cname = cp.text_input("Company name", "Example Services (Pvt) Ltd")
profile = cp.text_area("Company details (experience, turnover, certifications, projects, equipment, staff)", default_profile, height=220)
sector = cp.text_input("Industry or sector (optional)", "")
model = cp.text_input("AI model", "openai/gpt-oss-120b")
mode = cp.radio("Analysis mode", ["Full document (most accurate, slower)", "Fast (most relevant pages only)"])
per = cp.slider("Pages per AI call (full mode)", 2, 8, 4)
n_fast = cp.slider("Pages to analyse (fast mode)", 4, 30, 10)
ocr_on = cp.checkbox("Read scanned pages with OCR (slow, first 60 pages)", True)
full = mode.startswith("Full")
ctx = "Sector: " + (sector or "not specified") + "\n\n"

keywords = ["eligib", "qualification", "bid security", "earnest money", "bid bond", "performance guarantee", "deadline", "closing date", "bid data sheet", "experience", "turnover", "blacklist", "penalt", "liquidated", "evaluation criteria", "documents required", "mandatory", "disqualif"]
boq_words = ["bill of quantit", "boq", "schedule of requirements", "schedule of prices", "price schedule", "bill of material", "unit price", "item no", "quantity"]
def score(p): return sum(p["text"].lower().count(k) for k in keywords)

map_prompt = 'You are reading part of a tender document. Return ONLY valid JSON with these keys: tender_title, tender_number, procuring_agency, tender_type (Goods, Works, Services, Consultancy or Other), scope_summary (2 sentences), deadline, bid_security, evaluation_criteria (short text), required_documents (list of short strings), eligibility (list of objects with keys requirement, page, quote), penalties_and_risks (list of objects with keys clause, page, risk_level as Low, Medium or High, reason). Include only what appears in THIS text. Use null or an empty list if nothing is found. For every page field copy the tag shown before the text, for example p12. Keep each quote under 20 words. Do not invent anything.'
task = 'You are a tender compliance officer. Compare each tender eligibility requirement with the company profile. Return ONLY valid JSON with one key, results, a list of objects with keys: requirement, page, status, reason. status must be exactly Met, Not Met or Needs Review. Use Needs Review when the profile does not give enough information. Keep each reason to one short sentence.'
writer = 'You are a tender proposal writer. Write a technical proposal draft for this tender on behalf of the company. Return ONLY valid JSON with exactly these keys: understanding_of_scope, methodology, resources_and_team, work_plan_and_timeline, quality_health_safety_and_risk, compliance_statement. Each value must be 1-2 short paragraphs of plain text. Use only facts from the tender and company profile. Do not invent numbers, dates or certificates. If information is missing, write [TO BE COMPLETED].'

def analyze(b, name):
    pages = read(b, ocr_on)
    if sum(len(p["text"]) for p in pages) < 200: return {"error": name + ": no readable text found. If it is scanned, turn on OCR in the settings."}
    usable = [p for p in pages if len(p["text"].strip()) > 80]
    use = usable if full else sorted(sorted(usable, key=score, reverse=True)[:n_fast], key=lambda p: p["page"])
    use = [p for p in use if score(p) > 0 or full]
    if not use: return {"error": name + ": no tender terms found in the readable text."}
    batches = [use[i:i + per] for i in range(0, len(use), per)]
    bar = st.progress(0.0, text="Reading " + name + " (" + str(len(batches)) + " AI calls)...")
    raw = [(bar.progress((i + 1) / len(batches)), ask(ctx + map_prompt + "\n\nTEXT:\n" + "\n".join("[p" + str(p["page"]) + "]\n" + p["text"][:3000] for p in bt), model))[1] for i, bt in enumerate(batches)]
    bar.empty()
    maps = [m if isinstance(m, dict) else {} for m in raw]
    data = {k: first(maps, k) for k in ["tender_title", "tender_number", "procuring_agency", "tender_type", "scope_summary", "deadline", "bid_security"]}
    data["evaluation_criteria"] = " ".join(dict.fromkeys(str(m["evaluation_criteria"]) for m in maps if m.get("evaluation_criteria")))[:1500]
    data["required_documents"] = merge(maps, "required_documents")
    eligibility = [x for x in merge(maps, "eligibility") if isinstance(x, dict)][:80]
    risks = [x for x in merge(maps, "penalties_and_risks") if isinstance(x, dict)]
    groups = [eligibility[i:i + 15] for i in range(0, len(eligibility), 15)]
    results = [r for g in groups for r in (ask(task + "\n\nCOMPANY PROFILE:\n" + cname + "\n" + profile + "\n\nELIGIBILITY REQUIREMENTS:\n" + json.dumps(g), model).get("results") or []) if isinstance(r, dict)]
    df_c = pd.DataFrame(results, columns=["requirement", "page", "status", "reason"])
    df_r = pd.DataFrame(risks, columns=["clause", "page", "risk_level", "reason"])
    df_b = boq(b, tuple([p["page"] for p in pages if any(k in p["text"].lower() for k in boq_words)][:15])).fillna("").astype(str)
    df_b.columns = [str(c) for c in df_b.columns]
    sections = ask(ctx + writer + "\n\nTENDER:\n" + json.dumps(data)[:8000] + "\n\nCOMPANY:\n" + cname + "\n" + profile + "\n\nCOMPLIANCE RESULTS:\n" + json.dumps(results)[:4000], model, 0.3)
    doc = Document()
    doc.add_heading("Technical Proposal", 0)
    doc.add_paragraph("Tender: " + str(data.get("tender_title")))
    doc.add_paragraph("Submitted by: " + cname)
    for k, v in sections.items(): doc.add_heading(k.replace("_", " ").title(), 1); doc.add_paragraph(str(v))
    doc.add_heading("Eligibility Compliance Summary", 1)
    for r in results: doc.add_paragraph(str(r.get("status")) + ": " + str(r.get("requirement")) + " (" + str(r.get("page")) + ")", style="List Bullet")
    dbuf = io.BytesIO()
    doc.save(dbuf)
    xbuf = io.BytesIO()
    df_b.to_excel(xbuf, index=False)
    return {"name": name, "kb": len(b) // 1024, "n_pages": len(pages), "used": [p["page"] for p in use], "calls": len(batches), "snippet": " ".join((usable[0]["text"] if usable else "").split())[:120], "data": data, "df_c": df_c, "df_r": df_r, "df_b": df_b, "sections": sections, "word": dbuf.getvalue(), "excel": xbuf.getvalue()}

files = st.file_uploader("Upload one or more tender documents (PDF). Each file is analysed separately.", type="pdf", accept_multiple_files=True)
if not files: st.stop()
opts = {f.name + " [" + hashlib.md5(f.getvalue()).hexdigest()[:6] + "]": f for f in files}
choice = st.selectbox("Tender to analyse and view", list(opts))
c1, c2 = st.columns(2)
run_one = c1.button("Analyze selected tender")
run_all = c2.button("Analyze all uploaded tenders, one by one")
store = st.session_state.setdefault("store", {})
todo = [choice] if run_one else list(opts) if run_all else []
[store.__setitem__(k, analyze(opts[k].getvalue(), opts[k].name)) for k in todo]

rows = [{"File": k, "Title": str(v["data"].get("tender_title")), "Type": str(v["data"].get("tender_type")), "Deadline": str(v["data"].get("deadline")), "Bid security": str(v["data"].get("bid_security")), "Met": int((v["df_c"]["status"] == "Met").sum()), "Not Met": int((v["df_c"]["status"] == "Not Met").sum()), "Needs Review": int((v["df_c"]["status"] == "Needs Review").sum())} for k, v in store.items() if k in opts and "data" in v]
if len(rows) > 1: st.expander("Compare all analysed tenders", expanded=True).dataframe(pd.DataFrame(rows), use_container_width=True)

if choice not in store: st.info("Tap one of the Analyze buttons to start."); st.stop()
r = store[choice]
if "error" in r: st.error(r["error"]); st.stop()
data, df_c, df_r, df_b, sections = r["data"], r["df_c"], r["df_r"], r["df_b"], r["sections"]

st.success("Showing results for: " + r["name"] + ". Always check the results against the original document.")
tab1, tab2, tab3, tab4, tab5 = st.tabs(["Summary", "Eligibility", "Documents & Risks", "Price Schedule / BOQ", "Draft Proposal"])

tab1.caption("Source file: " + r["name"] + " | " + str(r["kb"]) + " KB | " + str(r["n_pages"]) + " pages | starts with: " + r["snippet"])
tab1.subheader(str(data.get("tender_title")))
tab1.write("Tender no: " + str(data.get("tender_number")) + " | Type: " + str(data.get("tender_type")))
tab1.write("Agency: " + str(data.get("procuring_agency")))
tab1.write("Scope: " + str(data.get("scope_summary")))
tab1.write("Deadline: " + str(data.get("deadline")))
tab1.write("Bid security: " + str(data.get("bid_security")))
tab1.write("Pages analysed: " + str(len(r["used"])) + " of " + str(r["n_pages"]) + " | AI calls: " + str(r["calls"]))
tab1.info("No eligibility results.") if df_c.empty else tab1.bar_chart(df_c["status"].value_counts())

tab2.dataframe(df_c, use_container_width=True)

tab3.subheader("Required documents")
for d in data["required_documents"]: tab3.write("- " + str(d))
tab3.subheader("Evaluation criteria")
tab3.write(str(data.get("evaluation_criteria")))
tab3.subheader("Penalties and risky clauses")
tab3.dataframe(df_r, use_container_width=True)

tab4.info("No price or BOQ tables found in this document.") if df_b.empty else tab4.dataframe(df_b, use_container_width=True)
tab4.download_button("Download table (Excel)", r["excel"], "boq.xlsx")

for k, v in sections.items(): tab5.subheader(k.replace("_", " ").title()); tab5.write(v)
tab5.download_button("Download proposal (Word)", r["word"], "proposal.docx")
