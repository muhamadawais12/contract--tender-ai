import io, json
import pandas as pd
import pdfplumber
import streamlit as st
from docx import Document
from groq import Groq

MODEL = "openai/gpt-oss-120b"
st.set_page_config(page_title="Mining Tender AI", layout="wide")
company = json.load(open("data/company.json"))

@st.cache_data(show_spinner="Reading PDF...")
def read(b): return [{"page": i, "text": p.extract_text() or ""} for i, p in enumerate(pdfplumber.open(io.BytesIO(b)).pages, start=1)]

@st.cache_data(show_spinner="Asking AI...")
def ask(prompt, temp=0.0): return json.loads(client.chat.completions.create(model=MODEL, messages=[{"role": "user", "content": prompt}], response_format={"type": "json_object"}, temperature=temp).choices[0].message.content)

@st.cache_data(show_spinner="Finding BOQ tables...")
def boq(b, nums): return pd.DataFrame([[n] + [c or "" for c in row] for n in nums for t in pdfplumber.open(io.BytesIO(b)).pages[n-1].extract_tables() for row in t if row])

st.title("Mining Tender & Proposal Builder")
st.caption("Each user needs their own free Groq API key from console.groq.com. Your key is used only in your session and is not stored.")
api_key = st.text_input("Enter your Groq API key", type="password")
if not api_key: st.stop()
client = Groq(api_key=api_key)

uploaded = st.file_uploader("Upload an RFP (PDF)", type="pdf")
if not uploaded: st.stop()

b = uploaded.getvalue()
pages = read(b)

keywords = ["eligib", "qualification", "bid security", "earnest money", "deadline", "bid data sheet", "experience", "turnover", "blacklist", "penalt", "liquidated"]
hits = [p for p in pages if any(k in p["text"].lower() for k in keywords)]
chunk = "\n".join("[Page " + str(p["page"]) + "]\n" + p["text"] for p in hits[:12])

instructions = 'You are reading a tender document. Extract the following and return ONLY valid JSON with these keys: tender_title, procuring_agency, deadline, bid_security, eligibility. The eligibility value must be a list of objects, each with the keys requirement, page (a number) and quote (a short exact quote). Use null if something is not found.'
data = ask(instructions + "\n\nTEXT:\n" + chunk)
eligibility = data.get("eligibility") or []

task = 'You are a tender compliance officer. Compare each tender eligibility requirement with the company profile. Return ONLY valid JSON with one key, results, a list of objects with keys: requirement, page, status, reason. status must be exactly Met, Not Met or Needs Review. Use Needs Review when the profile does not give enough information. Keep each reason to one short sentence.'
result = ask(task + "\n\nCOMPANY PROFILE:\n" + json.dumps(company) + "\n\nELIGIBILITY REQUIREMENTS:\n" + json.dumps(eligibility))
df_c = pd.DataFrame(result.get("results", []), columns=["requirement", "page", "status", "reason"])

boq_words = ["bill of quantit", "boq", "schedule of requirements", "unit price", "item no", "quantity"]
boq_pages = tuple([p["page"] for p in pages if any(k in p["text"].lower() for k in boq_words)][:15])
df_b = boq(b, boq_pages)

writer = 'You are a mining tender proposal writer. Write a technical proposal draft for this tender on behalf of the company. Return ONLY valid JSON with exactly these keys: understanding_of_scope, methodology, team_and_equipment, work_plan_and_timeline, quality_and_safety, compliance_statement. Each value must be 1-2 short paragraphs of plain text. Use only facts from the tender and company profile. Do not invent numbers, dates or certificates.'
sections = ask(writer + "\n\nTENDER:\n" + json.dumps(data) + "\n\nCOMPANY:\n" + json.dumps(company) + "\n\nCOMPLIANCE RESULTS:\n" + json.dumps(result), 0.3)

doc = Document()
doc.add_heading("Technical Proposal", 0)
doc.add_paragraph("Tender: " + str(data.get("tender_title")))
doc.add_paragraph("Submitted by: " + company["name"])
for k, v in sections.items(): doc.add_heading(k.replace("_", " ").title(), 1); doc.add_paragraph(str(v))
doc.add_heading("Eligibility Compliance Summary", 1)
for r in result.get("results", []): doc.add_paragraph(str(r.get("status")) + ": " + str(r.get("requirement")) + " (page " + str(r.get("page")) + ")", style="List Bullet")
dbuf = io.BytesIO()
doc.save(dbuf)

xbuf = io.BytesIO()
df_b.to_excel(xbuf, index=False)

tab1, tab2, tab3, tab4 = st.tabs(["Summary", "Eligibility", "BOQ", "Draft Proposal"])

tab1.subheader(str(data.get("tender_title")))
tab1.write("Agency: " + str(data.get("procuring_agency")))
tab1.write("Deadline: " + str(data.get("deadline")))
tab1.write("Bid security: " + str(data.get("bid_security")))
tab1.write("Pages read: " + str(len(pages)) + " | Relevant pages used: " + str(len(hits[:12])))
tab1.bar_chart(df_c["status"].value_counts())

tab2.dataframe(df_c, use_container_width=True)

tab3.info("No BOQ tables found in this document.") if df_b.empty else tab3.dataframe(df_b, use_container_width=True)
tab3.download_button("Download BOQ (Excel)", xbuf.getvalue(), "boq.xlsx")

for k, v in sections.items(): tab4.subheader(k.replace("_", " ").title()); tab4.write(v)
tab4.download_button("Download proposal (Word)", dbuf.getvalue(), "proposal.docx")
