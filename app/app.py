import io, json, json_repair, hashlib
import pandas as pd
import pdfplumber, pytesseract
import streamlit as st
from docx import Document
from groq import Groq

st.set_page_config(page_title="Tender AI", layout="wide", initial_sidebar_state="expanded")

MODEL = "openai/gpt-oss-120b"
PER_CALL = 4
N_FAST = 10
OCR_ON = True

def clean(x): return "; ".join(str(k).replace("_", " ").title() + ": " + clean(v) for k, v in x.items() if v) if isinstance(x, dict) else "; ".join(clean(i) for i in x if i) if isinstance(x, (list, tuple)) else ("" if x is None else str(x))
def nf(x): return clean(x) or "Not found in the document"
def tidy(df): return df.copy() if df.empty else df.apply(lambda c: c.map(clean))

def ptext(p, ocr): t = p.extract_text() or ""; return t if len(t.strip()) > 30 or not ocr or p.page_number > 60 else pytesseract.image_to_string(p.to_image(resolution=150).original)

@st.cache_data(show_spinner="Reading PDF (scanned pages are slower)...")
def read(b, ocr): pdf = pdfplumber.open(io.BytesIO(b)); return [{"page": p.page_number, "text": ptext(p, ocr)} for p in pdf.pages]

@st.cache_data(show_spinner=False)
def ask(prompt, model, temp=0.0): x = json_repair.loads(client.chat.completions.create(model=model, messages=[{"role": "user", "content": prompt}], response_format={"type": "json_object"}, temperature=temp).choices[0].message.content); return x if isinstance(x, dict) else {}

@st.cache_data(show_spinner="Finding price tables...")
def boq(b, nums): return pd.DataFrame([[n] + [c or "" for c in row] for n in nums for t in pdfplumber.open(io.BytesIO(b)).pages[n-1].extract_tables() for row in t if row])

def ctext(b, name): return "\n".join(p["text"] for p in read(b, OCR_ON))[:12000] if name.lower().endswith(".pdf") else "\n".join(x.text for x in Document(io.BytesIO(b)).paragraphs)[:12000] if name.lower().endswith(".docx") else b.decode("utf-8", "ignore")[:12000]

profile_prompt = 'You are reading a company profile document. Return ONLY valid JSON with these keys: company_name, years_experience, annual_turnover, registrations (list), certifications (list), similar_projects (list of short strings), equipment (list), key_staff (list), blacklisted, other_facts (list). Use null or an empty list if something is not stated. Do not invent anything.'

@st.cache_data(show_spinner="Reading your company profile...")
def company_from(b, name): return ask(profile_prompt + "\n\nTEXT:\n" + ctext(b, name), MODEL)

def first(maps, key): return next((m.get(key) for m in maps if m.get(key)), None)
def merge(maps, key): d = {}; _ = [d.setdefault((str(x.get("requirement") or x.get("clause")) if isinstance(x, dict) else str(x)).lower()[:80], x) for m in maps for x in (m.get(key) or [])]; return list(d.values())
keywords = ["eligib", "qualification", "bid security", "earnest money", "bid bond", "performance guarantee", "deadline", "closing date", "bid data sheet", "experience", "turnover", "blacklist", "penalt", "liquidated", "evaluation criteria", "documents required", "mandatory", "disqualif", "scope of work", "deliverable", "specification", "terms of reference"]
boq_words = ["bill of quantit", "boq", "schedule of requirements", "schedule of prices", "price schedule", "bill of material", "unit price", "item no", "quantity"]
def score(p): return sum(p["text"].lower().count(k) for k in keywords)

map_prompt = 'You are reading part of a tender document. Return ONLY valid JSON with these keys: tender_title (the goods, works or services being procured, not the project or department name), tender_number, procuring_agency, tender_type (Goods, Works, Services, Consultancy or Other), scope_summary (2 sentences), delivery_period (delivery time or contract duration), deadline, bid_security, evaluation_criteria (short text), scope_of_work (list of short strings: main work items, deliverables or specifications), required_documents (list of short strings), eligibility (list of objects with keys category as Experience, Turnover, Registration, Certification, Equipment, Staff, Similar projects, Documents or Other, requirement, page, quote), penalties_and_risks (list of objects with keys clause, page, risk_level as Low, Medium or High, reason). Include only what appears in THIS text. Use null or an empty list if nothing is found. For every page field copy the tag shown before the text, for example p12. Keep each quote under 20 words. Do not invent anything.'
task = 'You are a tender compliance officer. Compare each tender eligibility requirement with the company profile. Return ONLY valid JSON with one key, results, a list of objects with keys: requirement, page, status, reason. status must be exactly Met, Not Met or Needs Review. Use Needs Review when the profile does not give enough information. Keep each reason to one short sentence.'
writer = 'You are a tender proposal writer. Write a technical proposal draft for this tender on behalf of the company. Return ONLY valid JSON with exactly these keys: understanding_of_scope, methodology, resources_and_team, work_plan_and_timeline, quality_health_safety_and_risk, compliance_statement. Each value must be 1-2 short paragraphs of plain text. Use only facts from the tender and the company profile. Do not invent numbers, dates, projects or certificates. If information is missing, write [TO BE COMPLETED].'

def analyze(b, name, full):
    pages = read(b, OCR_ON)
    if sum(len(p["text"]) for p in pages) < 200: return {"error": name + ": no readable text found (the PDF may be scanned with poor quality)."}
    usable = [p for p in pages if len(p["text"].strip()) > 80]
    use = usable if full else sorted(sorted(usable, key=score, reverse=True)[:N_FAST], key=lambda p: p["page"])
    use = [p for p in use if score(p) > 0 or full]
    if not use: return {"error": name + ": no tender terms found in the readable text."}
    batches = [use[i:i + PER_CALL] for i in range(0, len(use), PER_CALL)]
    bar = st.progress(0.0, text="Reading " + name + " (" + str(len(batches)) + " AI calls)...")
    raw = [(bar.progress((i + 1) / len(batches)), ask(map_prompt + "\n\nTEXT:\n" + "\n".join("[p" + str(p["page"]) + "]\n" + p["text"][:3000] for p in bt), MODEL))[1] for i, bt in enumerate(batches)]
    bar.empty()
    maps = [m if isinstance(m, dict) else {} for m in raw]
    data = {k: clean(first(maps, k)) for k in ["tender_title", "tender_number", "procuring_agency", "tender_type", "scope_summary", "delivery_period", "deadline", "bid_security"]}
    data["evaluation_criteria"] = " ".join(dict.fromkeys(clean(m["evaluation_criteria"]) for m in maps if m.get("evaluation_criteria")))[:1500]
    data["required_documents"] = [clean(x) for x in merge(maps, "required_documents")]
    scope = [clean(x) for x in merge(maps, "scope_of_work")][:60]
    eligibility = [x for x in merge(maps, "eligibility") if isinstance(x, dict)][:80]
    risks = [x for x in merge(maps, "penalties_and_risks") if isinstance(x, dict)]
    df_req = tidy(pd.DataFrame(eligibility, columns=["category", "requirement", "page", "quote"]))
    df_r = tidy(pd.DataFrame(risks, columns=["clause", "page", "risk_level", "reason"]))
    df_b = boq(b, tuple([p["page"] for p in pages if any(k in p["text"].lower() for k in boq_words)][:15])).fillna("").astype(str)
    df_b.columns = [str(c) for c in df_b.columns]
    xbuf = io.BytesIO()
    df_b.to_excel(xbuf, index=False)
    return {"name": name, "kb": len(b) // 1024, "n_pages": len(pages), "used": [p["page"] for p in use], "calls": len(batches), "snippet": " ".join((usable[0]["text"] if usable else "").split())[:120], "data": data, "scope": scope, "eligibility": eligibility, "df_req": df_req, "df_r": df_r, "df_b": df_b, "excel": xbuf.getvalue()}

def run(k, mode, opts):
    try: st.session_state["store"][k + mode] = analyze(opts[k].getvalue(), opts[k].name, mode == "full")
    except Exception as e: st.session_state["store"][k + mode] = {"error": "Could not finish " + opts[k].name + ". Wait a minute and tap an analysis button to try again. (" + str(e)[:150] + ")"}

def prepare(res, company):
    data = res["data"]
    cname = clean(company.get("company_name")) or "[Company name]"
    cjson = json.dumps(company) if company else "No company profile was provided."
    eligibility = res["eligibility"]
    groups = [eligibility[i:i + 15] for i in range(0, len(eligibility), 15)]
    results = [r for g in groups for r in (ask(task + "\n\nCOMPANY PROFILE:\n" + cjson + "\n\nELIGIBILITY REQUIREMENTS:\n" + json.dumps(g), MODEL).get("results") or []) if isinstance(r, dict)] if company else [{"requirement": x.get("requirement"), "page": x.get("page"), "status": "Needs Review", "reason": "No company profile uploaded."} for x in eligibility]
    df_c = tidy(pd.DataFrame(results, columns=["requirement", "page", "status", "reason"]))
    sections = {k: clean(v) for k, v in ask(writer + "\n\nTENDER:\n" + json.dumps(data)[:8000] + "\n\nSCOPE OF WORK:\n" + json.dumps(res["scope"])[:3000] + "\n\nCOMPANY:\n" + cname + "\n" + cjson + "\n\nCOMPLIANCE RESULTS:\n" + json.dumps(results)[:4000], MODEL, 0.3).items()}
    doc = Document()
    doc.add_heading("Technical Proposal", 0)
    doc.add_paragraph("Tender: " + nf(data.get("tender_title")))
    doc.add_paragraph("Submitted by: " + cname)
    for k, v in sections.items(): doc.add_heading(k.replace("_", " ").title(), 1); doc.add_paragraph(v)
    doc.add_heading("Eligibility Compliance Summary", 1)
    for _, r in df_c.iterrows(): doc.add_paragraph(clean(r["status"]) + ": " + clean(r["requirement"]) + " (" + clean(r["page"]) + ")", style="List Bullet")
    dbuf = io.BytesIO()
    doc.save(dbuf)
    return {"cname": cname, "has_company": bool(company), "df_c": df_c, "sections": sections, "word": dbuf.getvalue()}

def page1():
    st.header("1. Evaluate tender and scope of work")
    st.caption("Upload tenders and get the summary, scope of work, bidder requirements, documents, risks and BOQ. No company profile needed. Each PDF is analysed separately.")
    files = st.file_uploader("Upload one or more tender documents (PDF)", type="pdf", accept_multiple_files=True, key="tender_files")
    if not files: st.info("Upload a tender PDF to begin."); return
    opts = {f.name + " [" + hashlib.md5(f.getvalue()).hexdigest()[:6] + "]": f for f in files}
    store = st.session_state.setdefault("store", {})
    c1, c2, c3 = st.columns(3)
    if c1.button("Quick analysis (faster)"): st.session_state["mode"] = "quick"; st.session_state["store"] = {k: v for k, v in store.items() if "error" not in v}
    if c2.button("Full analysis (most accurate, slower)"): st.session_state["mode"] = "full"; st.session_state["store"] = {k: v for k, v in store.items() if "error" not in v}
    if c3.button("Clear results"): st.session_state["mode"] = None; st.session_state["store"] = {}; st.session_state["props"] = {}
    mode = st.session_state.get("mode")
    if not mode: st.info("Tap Quick analysis or Full analysis to start. Each PDF is analysed automatically, one by one."); return
    store = st.session_state["store"]
    st.info("Mode: " + ("Full document" if mode == "full" else "Quick (most relevant pages)"))
    _ = [run(k, mode, opts) for k in opts if k + mode not in store]
    choice = st.selectbox("Tender to view", list(opts))
    rows = [{"File": k, "Title": nf(v["data"].get("tender_title")), "Type": nf(v["data"].get("tender_type")), "Deadline": nf(v["data"].get("deadline")), "Bid security": nf(v["data"].get("bid_security")), "Requirements found": len(v["eligibility"])} for k in opts for v in [store.get(k + mode, {})] if "data" in v]
    if len(rows) > 1: st.expander("Compare all analysed tenders", expanded=True).dataframe(pd.DataFrame(rows), use_container_width=True)
    r = store.get(choice + mode, {})
    if "error" in r: st.error(r["error"]); return
    if "data" not in r: st.info("No result for this file yet."); return
    data = r["data"]
    st.success("Showing results for: " + r["name"] + ". Always check the results against the original document. Next step: open 'Prepare proposal' in the sidebar.")
    tab1, tab2, tab3, tab4 = st.tabs(["Summary & Scope", "Bidder Requirements", "Documents & Risks", "Price Schedule / BOQ"])
    tab1.caption("Source file: " + r["name"] + " | " + str(r["kb"]) + " KB | " + str(r["n_pages"]) + " pages | starts with: " + r["snippet"])
    tab1.subheader(nf(data.get("tender_title")))
    tab1.write("Tender no: " + nf(data.get("tender_number")) + " | Type: " + nf(data.get("tender_type")))
    tab1.write("Agency: " + nf(data.get("procuring_agency")))
    tab1.write("Deadline: " + nf(data.get("deadline")))
    tab1.write("Bid security: " + nf(data.get("bid_security")))
    tab1.write("Delivery or contract period: " + nf(data.get("delivery_period")))
    tab1.write("Summary: " + nf(data.get("scope_summary")))
    tab1.subheader("Scope of work")
    if not r["scope"]: tab1.write("Not found in the document")
    for d in r["scope"]: tab1.write("- " + d)
    tab1.caption("Pages analysed: " + str(len(r["used"])) + " of " + str(r["n_pages"]) + " | AI calls: " + str(r["calls"]))
    tab2.subheader("What the tender requires from the bidder")
    tab2.dataframe(r["df_req"], use_container_width=True)
    tab3.subheader("Required documents")
    if not data["required_documents"]: tab3.write("Not found in the document")
    for d in data["required_documents"]: tab3.write("- " + d)
    tab3.subheader("Evaluation criteria")
    tab3.write(nf(data.get("evaluation_criteria")))
    tab3.subheader("Penalties and risky clauses")
    tab3.dataframe(r["df_r"], use_container_width=True)
    if r["df_b"].empty: tab4.info("No price or BOQ tables found in this document.")
    else: tab4.dataframe(r["df_b"], use_container_width=True)
    tab4.download_button("Download table (Excel)", r["excel"], "boq.xlsx")

def page2():
    st.header("2. Prepare proposal")
    st.caption("Pick a tender you already analysed, add your company profile, and get a compliance check and a draft proposal.")
    store = st.session_state.get("store", {})
    ready = {v["name"] + " (" + ("full" if k.endswith("full") else "quick") + " analysis)": k for k, v in store.items() if "data" in v}
    if not ready: st.info("First analyse a tender in feature 1 (Evaluate tender and scope of work)."); return
    label = st.selectbox("Tender to respond to", list(ready))
    key = ready[label]
    res = store[key]
    st.write("Tender: " + nf(res["data"].get("tender_title")) + " | Deadline: " + nf(res["data"].get("deadline")) + " | Requirements found: " + str(len(res["eligibility"])))
    pf = st.file_uploader("Upload your company profile (optional: PDF, DOCX or TXT)", type=["pdf", "docx", "txt"], key="company_file")
    st.caption("Without a profile, every requirement shows Needs Review and the proposal uses [TO BE COMPLETED] for missing facts.")
    props = st.session_state.setdefault("props", {})
    if st.button("Check compliance and prepare proposal"):
        try: props[key] = prepare(res, company_from(pf.getvalue(), pf.name) if pf else {})
        except Exception as e: props[key] = {"error": "Could not finish. Wait a minute and tap the button again. (" + str(e)[:150] + ")"}
    r = props.get(key)
    if not r: return
    if "error" in r: st.error(r["error"]); return
    df_c = r["df_c"]
    st.success("Prepared for: " + r["cname"] + ". Always review the draft before submitting.")
    tab1, tab2 = st.tabs(["Compliance Check", "Draft Proposal"])
    if not r["has_company"]: tab1.info("Upload your company profile and tap the button again to get Met / Not Met results.")
    tab1.write("Met: " + str(int((df_c["status"] == "Met").sum())) + " | Not Met: " + str(int((df_c["status"] == "Not Met").sum())) + " | Needs Review: " + str(int((df_c["status"] == "Needs Review").sum())))
    tab1.dataframe(df_c, use_container_width=True)
    for k, v in r["sections"].items(): tab2.subheader(k.replace("_", " ").title()); tab2.write(v)
    tab2.download_button("Download proposal (Word)", r["word"], "proposal.docx")

st.title("Tender & Technical Proposal Builder")
st.sidebar.title("Settings")
api_key = st.sidebar.text_input("Groq API key", type="password")
st.sidebar.caption("Get a free key at console.groq.com. It is used only in your session and is not stored.")
page = st.sidebar.radio("Feature", ["1. Evaluate tender and scope of work", "2. Prepare proposal"])
if not api_key: st.info("Open the sidebar (arrow at the top left) and enter your Groq API key to start."); st.stop()
client = Groq(api_key=api_key, max_retries=8)
if page.startswith("1"): page1()
else: page2()
