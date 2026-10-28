"""
LangGraph Multi-Agent Workflow for Government Schemes
Implements router, vector RAG, graph RAG, and answer generation agents
"""

from langgraph.graph import StateGraph, END
from langchain_core.messages import HumanMessage, AIMessage
from langchain_groq import ChatGroq
from sentence_transformers import SentenceTransformer
from typing import TypedDict, List, Dict, Any, Annotated
from threading import Lock
import operator
import os
import re
from dotenv import load_dotenv

from app.core.graph_db import (
    get_driver,
    query_neo4j,
    NEO4J_CONNECTED,
    get_scheme_eligibility,
    get_scheme_benefits,
    get_scheme_documents,
    get_scheme_department
)
from app.config import GROQ_API_KEY, GROQ_MODEL
from app.core.scheme_relevance import no_matching_scheme, relevant_vector_documents
from app.core.scheme_output import clean_scheme_output

load_dotenv()


def _clean_llm_output(text: str) -> str:
    """Keep complete facts/sections while removing presentation artifacts."""
    return clean_scheme_output(text)


SECTION_ORDER = ["objective", "benefits", "eligibility", "documents", "process"]
SECTION_TITLES = {
    "objective": "📌 Objective:",
    "benefits": "💰 Main benefits:",
    "eligibility": "📋 Eligibility:",
    "documents": "📝 Documents:",
    "process": "🛠️ Process:"
}

SECTION_TITLES_HI = {
    "objective": "📌 उद्देश्य:",
    "benefits": "💰 मुख्य लाभ:",
    "eligibility": "📋 पात्रता:",
    "documents": "📝 दस्तावेज़:",
    "process": "🛠️ प्रक्रिया:"
}


def _contains_devanagari(text: str) -> bool:
    return any("\u0900" <= ch <= "\u097F" for ch in (text or ""))


def _detect_hindi_like_workflow(text: str) -> bool:
    """Mirror workflow.py Hindi detection (Devanagari + Hinglish patterns)."""
    if _contains_devanagari(text):
        return True

    text_lower = (text or "").lower()
    hinglish_patterns = [
        r'\b(kya|hai|hain|main|mujhe|tumhe|usko|inhe|unhe|mera|tera|uska|apka)\b',
        r'\b(kaise|kaisa|kaisi|kahan|kab|kitna|kitni|kitne|kaun|konsa)\b',
        r'\b(aur|lekin|par|tab|jab|agar|to|na|nahi|bilkul|bilkuli)\b',
        r'\b(kar|le|de|do|dena|lena|ana|jana|banana|chalna)\w*\b',
        r'\b(tha|the|thi|thaa)\b',
        r'\b(ta|te|ti|taa)\b',
        r'\b(bna|skta|skti|ske|sakta|sakti|sake)\w*\b',
        r'\b(job|card|scheme|yojana|labharthee|sarkaari|sarkari)\b',
    ]

    hinglish_matches = 0
    for pattern in hinglish_patterns:
        hinglish_matches += len(re.findall(pattern, text_lower))

    return hinglish_matches >= 1


def _translate_query_to_english_for_retrieval(query: str, language: str) -> str:
    """Convert non-English query to English for better hybrid retrieval."""
    text = (query or "").strip()
    if not text:
        return text

    is_hindi_like = _detect_hindi_like_workflow(text)

    # For non-Hindi English queries, keep text unchanged to preserve intent markers.
    if language == "en" and not is_hindi_like:
        return text

    # Lightweight deterministic replacements as fallback.
    replacements = {
        "योजना": "scheme",
        "लाभ": "benefits",
        "पात्रता": "eligibility",
        "दस्तावेज": "documents",
        "दस्तावेज़": "documents",
        "प्रक्रिया": "process",
        "कैसे": "how",
        "क्या": "what",
        "पीएम किसान": "pm kisan",
        "मनरेगा": "mgnrega",
        "फसल बीमा": "crop insurance",
        "शिक्षा": "education",
        "छात्रवृत्ति": "scholarship",
        "job card": "mgnrega employment jobcard",
        "jobcard": "mgnrega employment",
        "kaise": "how",
        "kya": "what",
        "kahan": "where",
        "kab": "when",
        "konsa": "which",
        "bna skta": "obtain get",
        "bana sakta": "obtain get",
        "bna sakti": "obtain get",
        "banana hai": "obtain get",
        "mgnrega": "mgnrega employment",
        "pm kisan": "pm kisan farmer",
        "prad mantri kisan": "pm kisan farmer",
        "labh": "benefits",
        "sahayta": "support benefits"
    }

    fallback_text = text
    for k, v in replacements.items():
        fallback_text = fallback_text.replace(k, v)

    if not LLM_READY or llm is None:
        return fallback_text

    try:
        prompt = f"""Translate the user query to concise English for search retrieval.
Keep scheme names/abbreviations unchanged.
Return only the translated query, no explanation.

Query: {text}"""
        response = llm.invoke(prompt)
        translated = (response.content or "").strip()
        return translated if translated else fallback_text
    except Exception:
        return fallback_text


def _translate_output_to_language(answer_text: str, language: str) -> str:
    """Translate final formatted answer to user-selected language."""
    if language != "hi":
        return answer_text

    if not answer_text:
        return answer_text

    # Fast deterministic replacements for common labels and fallback text.
    translated = answer_text
    translated = translated.replace("Scheme:", "योजना:")
    translated = translated.replace("Information not available in current data.", "वर्तमान डेटा में जानकारी उपलब्ध नहीं है।")

    # If LLM unavailable, return partially translated deterministic output.
    if not LLM_READY or llm is None:
        return translated

    try:
        prompt = f"""Translate the following response into Hindi (Devanagari).
Rules:
1. Keep numbers, currency, percentages, and scheme names unchanged.
2. Preserve bullet formatting and line breaks.
3. Do not add extra information.

Text:
{translated}"""
        response = llm.invoke(prompt)
        content = (response.content or "").strip()
        return content if content else translated
    except Exception:
        return translated


def _extract_requested_sections(query: str) -> List[str]:
    """Infer which sections user requested from the query text."""
    q = (query or "").lower()

    process_intent_markers = [
        "how can i", "how do i", "how to", "steps", "procedure",
        "apply", "application", "register", "make", "get", "obtain",
        "ban", "kaise", "apply for"
    ]
    process_intent = any(marker in q for marker in process_intent_markers)

    section_keywords = {
        "objective": ["objective", "purpose", "aim"],
        "benefits": ["benefit", "benefits", "advantage", "subsidy", "labh", "benifit", "benifits"],
        "eligibility": ["eligibility", "eligible", "criteria", "who can apply", "patrata", "eligiblity"],
        "documents": ["document", "documents", "required docs", "proof", "papers", "paperwork", "required"],
        "process": ["process", "how to apply", "application", "steps", "procedure", "apply", "register", "how can i", "how do i", "make", "get"]
    }

    requested = []
    for section, keywords in section_keywords.items():
        if any(k in q for k in keywords):
            requested.append(section)

    explicit_full = any(
        marker in q for marker in [
            "full detail", "full details", "complete details", "all details",
            "all information", "scheme details", "details of", "details about", "in detail", "detailed explanation"
        ]
    )

    # If user asks section-wise content explicitly, respect that.
    if requested:
        # Application/process-style asks should also show supporting docs and eligibility.
        if process_intent:
            if "documents" not in requested:
                requested.append("documents")
            if "eligibility" not in requested:
                requested.append("eligibility")

        # "only" should keep exactly requested sections.
        if "only" in q:
            return [s for s in SECTION_ORDER if s in requested]
        return [s for s in SECTION_ORDER if s in requested]

    # Full scheme query without section-specific ask.
    if explicit_full or ("scheme" in q or "yojana" in q or "what is" in q or "about" in q):
        return SECTION_ORDER.copy()

    # Action-oriented direct scheme asks (e.g. job card) should prioritize application details.
    if process_intent and _is_direct_scheme_query(q):
        return ["process", "documents", "eligibility"]

    # Direct scheme asks should include eligibility by default.
    if _is_direct_scheme_query(q):
        return ["objective", "benefits", "eligibility"]

    # Safe default for broad queries.
    return ["objective", "benefits", "eligibility"]


def _extract_scheme_name(vector_results: List[Any], graph_results: List[Dict]) -> str:
    """Best-effort scheme name extraction from retrieved content."""
    def display_name(value):
        return re.sub(
            r"^(?:(?:central|state|केंद्रीय|राज्य)\s+)?(?:scheme|योजना)\s+[a-z]*\d+\s*[:：–—-]\s*",
            "", str(value).strip(), count=1, flags=re.IGNORECASE,
        )

    for item in vector_results or []:
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        text = clean_scheme_output(text, max_chars=None)
        match = re.search(r"Scheme\s*:\s*([^\n\r\|]+)", text, flags=re.IGNORECASE)
        if match:
            return display_name(match.group(1))
        first_line = text.split("\n", 1)[0].strip()
        if first_line and len(first_line) <= 80:
            return display_name(first_line)

    for row in graph_results or []:
        if isinstance(row, dict):
            if row.get("scheme"):
                return display_name(row["scheme"])
            if row.get("name"):
                return display_name(row["name"])

    return ""


def _split_points(text: str) -> List[str]:
    """Split mixed paragraph/bullet text into concise points."""
    if not text:
        return []

    normalized = text.replace("\r", "\n")

    # Keep decimal values intact (e.g., 1.5%, Rs. 350) by avoiding dot-based splitting.
    # Split primarily on line breaks and strong separators.
    normalized = re.sub(r"\s*;\s*", "\n", normalized)
    normalized = re.sub(r"\s+\|\s+", "\n", normalized)
    chunks = re.split(r"\n+", normalized)

    points = []
    for chunk in chunks:
        part = chunk.strip(" -*•\t")
        if len(part) >= 8:
            points.append(part)
    return points


def _infer_scheme_tokens_from_query(query: str) -> List[str]:
    """Infer likely scheme tokens from user query for focused retrieval formatting."""
    q = (query or "").lower()

    mapping = {
        "pm kisan": ["pm_kisan", "pm kisan", "pradhan mantri kisan"],
        "pmfby": ["pmfby", "fasal bima", "crop insurance"],
        "mgnrega": ["mgnrega", "nrega", "job card"],
        "jal jeevan": ["jal jeevan", "nal jal", "tap water"],
        "krishi sinchai": ["krishi sinchai", "per drop more crop"]
    }

    for _, tokens in mapping.items():
        if any(token in q for token in tokens):
            return tokens
    return []


def _is_direct_scheme_query(query: str) -> bool:
    """Detect whether the query is directly about a known scheme/topic."""
    q = (query or "").lower()

    if _infer_scheme_tokens_from_query(q):
        return True

    direct_markers = [
        "crop insurance",
        "beekeeping",
        "horticulture",
        "jal jeevan",
        "nal jal",
        "pmfby",
        "mgnrega",
        "pm kisan"
    ]
    return any(marker in q for marker in direct_markers)


def _normalize_doc_text(text: str) -> str:
    """Normalize chunk text to improve section extraction."""
    if not text:
        return ""

    normalized = clean_scheme_output(text, max_chars=None)
    normalized = re.sub(r"\[SCHEME:[^\]]+\]", "", normalized, flags=re.IGNORECASE)

    # Put common section markers on new lines even when source is single-line.
    normalized = re.sub(
        r"\s+(Objective|Main\s+benefits|Benefits?|Eligibility(?:\s+criteria)?|Documents?|Application\s+Process|How\s+to\s+Apply|Process|Keywords)\s*:",
        r"\n\1:",
        normalized,
        flags=re.IGNORECASE
    )

    # Split common inline markers to avoid one long mixed sentence.
    normalized = re.sub(r"\s+(Key\s+Features|Work\s+Provided|Risks\s+Covered)\s*:", r"\n\1:", normalized, flags=re.IGNORECASE)

    # Rejoin PDF line wraps without merging headings or explicit bullet items.
    normalized = re.sub(r"(?<=\S)\n(?=[a-z0-9(])(?!\d+[.)]\s)", " ", normalized)

    # Drop trailing keywords metadata that pollutes output bullets.
    normalized = re.sub(r"\n?Keywords\s*:\s*.*$", "", normalized, flags=re.IGNORECASE | re.MULTILINE)

    return normalized.strip()


def _sanitize_point(point: str) -> str:
    """Clean extracted sentence/bullet point for final rendering."""
    if not point:
        return ""

    cleaned = point.strip()
    cleaned = re.sub(r"^(Objective|Main\s+benefits|Benefits?|Eligibility(?:\s+criteria)?|Documents?|Application\s+Process|How\s+to\s+Apply|Process)\s*:\s*", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"^[-*•\s]+", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    # Remove trailing marker tails when chunks were merged.
    cleaned = re.sub(r"\b(Key\s+Features|Work\s+Provided|Risks\s+Covered)\s*:.*$", "", cleaned, flags=re.IGNORECASE).strip()

    # Drop obvious incomplete fragments.
    if re.search(r"\brs\.?$", cleaned, flags=re.IGNORECASE):
        return ""
    if cleaned.endswith("("):
        return ""

    # Filter noisy/comparison/meta lines.
    noise_patterns = [
        r"\bvs\b",
        r"\btypes\s*:\b",
        r"\bgovernment schemes aim\b",
        r"\bkeywords\s*:\b"
    ]
    lower_cleaned = cleaned.lower()
    if any(re.search(p, lower_cleaned, flags=re.IGNORECASE) for p in noise_patterns):
        return ""

    return cleaned


def _get_section_fallback(query: str, scheme_name: str, section: str) -> List[str]:
    """Provide minimal deterministic fallback for high-frequency query types."""
    q = (query or "").lower()
    scheme = (scheme_name or "").lower()

    is_job_card_query = "job card" in q and ("mgnrega" in scheme or "nrega" in scheme)
    if not is_job_card_query:
        return []

    if section == "eligibility":
        return [
            "Adult members of rural households willing to do unskilled manual work.",
            "Applicant should belong to the Gram Panchayat area where the job card is requested."
        ]
    if section == "documents":
        return [
            "Identity proof (for example Aadhaar card).",
            "Address/residence proof.",
            "Passport-size photographs of adult household members.",
            "Bank or post-office account details for wage payment."
        ]
    if section == "process":
        return [
            "Visit your Gram Panchayat office and request a MGNREGA job-card application form.",
            "Submit the filled form with required documents and photos.",
            "After verification, the Gram Panchayat issues the job card.",
            "Use the job card to demand work under MGNREGA."
        ]

    return []


def _is_comparison_or_meta_doc(text: str) -> bool:
    lower_text = (text or "").lower()
    if "[scheme: comparison]" in lower_text:
        return True
    if " vs " in lower_text:
        return True
    if "scheme comparison" in lower_text:
        return True
    return False


def _select_primary_vector_docs(vector_results: List[Any], max_docs: int = 1) -> List[Any]:
    """Keep only top non-comparison docs to avoid cross-scheme contamination."""
    selected: List[Any] = []
    for item in vector_results or []:
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        if not text or _is_comparison_or_meta_doc(text):
            continue
        selected.append(item)
        if len(selected) >= max_docs:
            break
    return selected


def _extract_sections_from_vector(vector_results: List[Any]) -> Dict[str, List[str]]:
    """Extract objective/benefits/eligibility/documents/process from vector docs."""
    sections: Dict[str, List[str]] = {k: [] for k in SECTION_ORDER}

    heading_patterns = {
        "objective": r"(objective|purpose|aim)\s*:",
        "benefits": r"(main\s+benefits|benefits?)\s*:",
        "eligibility": r"(eligibility|eligibility\s+criteria|criteria)\s*:",
        "documents": r"(documents?|required\s+documents?)\s*:",
        "process": r"(application\s+process|process|how\s+to\s+apply|apply)\s*:"
    }

    for item in vector_results or []:
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        if not text:
            continue

        normalized = _normalize_doc_text(text)

        # Section-by-heading extraction.
        for section, pattern in heading_patterns.items():
            for match in re.finditer(pattern, normalized, flags=re.IGNORECASE):
                start = match.end()
                tail = normalized[start:]
                next_heading = re.search(
                    r"\n\s*(objective|purpose|aim|main\s+benefits|benefits?|eligibility|criteria|documents?|required\s+documents?|application\s+process|how\s+to\s+apply|process)\s*:",
                    tail,
                    flags=re.IGNORECASE
                )
                block = tail[:next_heading.start()] if next_heading else tail
                for point in _split_points(block)[:8]:
                    cleaned_point = _sanitize_point(point)
                    if cleaned_point and cleaned_point not in sections[section]:
                        sections[section].append(cleaned_point)

        # Explicit sections take precedence over sentence keyword guesses.
        explicit_sections = {
            section for section, pattern in heading_patterns.items()
            if re.search(pattern, normalized, flags=re.IGNORECASE)
        }

        # Keyword sentence fallback if explicit heading was missing.
        for sentence in _split_points(normalized):
            sentence = _sanitize_point(sentence)
            if not sentence:
                continue
            lower_sentence = sentence.lower()
            if "keywords:" in lower_sentence or lower_sentence.startswith("scheme:"):
                continue
            if "benefits" not in explicit_sections and any(k in lower_sentence for k in ["benefit", "subsidy", "financial support"]):
                if sentence not in sections["benefits"]:
                    sections["benefits"].append(sentence)
            if "eligibility" not in explicit_sections and any(k in lower_sentence for k in ["eligible", "eligibility", "criteria", "income", "age", "category"]):
                if any(skip in lower_sentence for skip in ["work provided", "road construction", "irrigation", "water conservation", "land development", "income security", "rural development", "poverty reduction", "provide 100 days"]):
                    continue
                if sentence not in sections["eligibility"]:
                    sections["eligibility"].append(sentence)
            if "documents" not in explicit_sections and any(k in lower_sentence for k in ["document", "aadhaar", "id proof", "certificate", "bank passbook"]):
                if sentence not in sections["documents"]:
                    sections["documents"].append(sentence)
            if "process" not in explicit_sections and re.search(r"\b(apply|application|register|submit|portal)\b", lower_sentence):
                if sentence not in sections["process"]:
                    sections["process"].append(sentence)
            if "objective" not in explicit_sections and any(k in lower_sentence for k in ["aim", "objective", "purpose", "scheme provides", "scheme supports"]):
                if sentence not in sections["objective"]:
                    sections["objective"].append(sentence)

    # Keep output short and clean.
    for key in sections:
        sections[key] = sections[key][:5]

    return sections


def _merge_graph_sections(sections: Dict[str, List[str]], graph_results: List[Dict]) -> Dict[str, List[str]]:
    """Merge Neo4j relationship results into section buckets."""
    merged = {k: list(v) for k, v in sections.items()}

    for row in graph_results or []:
        if not isinstance(row, dict):
            continue

        if row.get("criteria"):
            value = str(row["criteria"]).strip()
            if value and value not in merged["eligibility"]:
                merged["eligibility"].append(value)

        if row.get("benefit"):
            value = str(row["benefit"]).strip()
            if value and value not in merged["benefits"]:
                merged["benefits"].append(value)

        if row.get("document"):
            value = str(row["document"]).strip()
            if value and value not in merged["documents"]:
                merged["documents"].append(value)

        if row.get("department"):
            value = f"Managed by: {str(row['department']).strip()}"
            if value not in merged["objective"]:
                merged["objective"].append(value)

    for key in merged:
        merged[key] = merged[key][:5]

    return merged


def _format_structured_response(
    query: str,
    vector_results: List[Any],
    graph_results: List[Dict],
    requested_sections: List[str],
    language: str = "en"
) -> str:
    """RAG-first deterministic formatter; no LLM required for normal path."""
    # Start with top non-comparison chunks only.
    primary_docs = _select_primary_vector_docs(vector_results, max_docs=1)
    if primary_docs:
        vector_results = primary_docs

    tokens = _infer_scheme_tokens_from_query(query)
    if tokens:
        focused_results = []
        for item in vector_results or []:
            text = item.get("text", "") if isinstance(item, dict) else str(item)
            lower_text = text.lower()
            if any(token in lower_text for token in tokens):
                focused_results.append(item)
        if focused_results:
            vector_results = focused_results

    sections = _extract_sections_from_vector(vector_results)
    sections = _merge_graph_sections(sections, graph_results)
    scheme_name = _extract_scheme_name(vector_results, graph_results)

    lines: List[str] = []
    if scheme_name:
        lines.append(f"{'योजना' if language == 'hi' else 'Scheme'}: {scheme_name}")

    section_titles = SECTION_TITLES_HI if language == "hi" else SECTION_TITLES
    no_info_text = "वर्तमान डेटा में जानकारी उपलब्ध नहीं है।" if language == "hi" else "Information not available in current data."

    rendered_sections = 0
    for section in requested_sections:
        points = sections.get(section, [])

        if section in {"documents", "process"}:
            # Optional sections must be supported by retrieved data, never defaults.
            points = [point for point in points if not re.search(
                r"\b(?:not (?:available|provided|specified|mentioned)|no information|unknown)\b"
                r"|^n/?a[.!]?$|जानकारी उपलब्ध नहीं|उल्लेख नहीं",
                point, flags=re.IGNORECASE
            )]
        elif not points:
            points = _get_section_fallback(query=query, scheme_name=scheme_name, section=section)

        if not points:
            continue

        lines.append(section_titles[section])
        rendered_sections += 1
        if section == "objective":
            lines.append(points[0])
        else:
            for point in points[:4]:
                lines.append(f"- {point}")
        lines.append("")

    return "\n".join(lines).strip() if rendered_sections else no_info_text

# ============================================================
# STATE DEFINITION
# ============================================================

class AgentState(TypedDict):
    """State passed between agents in the workflow"""
    
    # User input
    query: str
    original_query: str
    
    # Routing decision
    query_type: str  # "vector", "graph", "hybrid"
    
    # Results
    vector_results: Annotated[List[str], operator.add]
    graph_results: Annotated[List[Dict], operator.add]
    
    # Final output
    final_answer: str
    
    # Language handling
    language: str  # en, hi
    
    # Tracking steps
    intermediate_steps: Annotated[List[str], operator.add]
    
    # Messages for LLM
    messages: Annotated[List[Any], operator.add]


# ============================================================
# INITIALIZE COMPONENTS
# ============================================================

# ChromaDB collection (from existing app setup)
chroma_collection = None
CHROMADB_READY = False

# Preloaded at application startup; lazy retry preserves retrieval after a
# temporary startup failure. The same model instance is reused by all queries.
embedding_model = None
_embedding_model_lock = Lock()

# LLM
llm = None
LLM_READY = False

if GROQ_API_KEY:
    try:
        import httpx
        llm = ChatGroq(
            api_key=GROQ_API_KEY,
            base_url="https://api.groq.com",
            model=GROQ_MODEL,
            temperature=0,
            http_client=httpx.Client(timeout=45.0, verify=True, follow_redirects=False),
            http_async_client=httpx.AsyncClient(timeout=45.0, verify=True, follow_redirects=False),
        )
        LLM_READY = True
        print("[OK] LLM initialized")
    except Exception as e:
        print(f"[WARN] LLM initialization failed: {type(e).__name__}")


def set_chromadb_collection(collection):
    """Set ChromaDB collection from main app"""
    global chroma_collection, CHROMADB_READY
    chroma_collection = collection
    CHROMADB_READY = collection is not None
    if CHROMADB_READY:
        print("[OK] Scheme knowledge collection configured")


def get_embedding_model():
    global embedding_model
    if embedding_model is None:
        with _embedding_model_lock:
            if embedding_model is None:
                embedding_model = SentenceTransformer("all-MiniLM-L6-v2", trust_remote_code=False)
    return embedding_model


def warmup_vector_search():
    """Load the model and Chroma vector index without generating an LLM answer."""
    if not CHROMADB_READY or chroma_collection is None or chroma_collection.count() == 0:
        return False
    model = get_embedding_model()
    vector = list(map(float, model.encode(["government scheme"])[0]))
    # Opening the collection alone can leave its vector index cold until query().
    chroma_collection.query(query_embeddings=[vector], n_results=1)
    return True


# ============================================================
# AGENT FUNCTIONS
# ============================================================

def router_agent(state: AgentState) -> AgentState:
    """
    Routes query to vector, graph, or hybrid search
    """
    query = state.get("original_query", state["query"]).lower()
    
    graph_keywords = [
        "who", "which", "department", "officer",
        "managed by", "responsible", "belongs to",
        "documents required", "eligibility criteria",
        "how many", "relation", "connect", "link"
    ]

    section_keywords = [
        "benefits", "benefit", "eligibility", "eligible", "criteria",
        "documents", "document", "objective", "overview", "details",
        "process", "how to apply", "application", "scheme", "yojana"
    ]

    graph_score = sum(1 for kw in graph_keywords if kw in query)
    section_score = sum(1 for kw in section_keywords if kw in query)

    # RAG-first default for scheme Q&A is hybrid so both vector and graph can contribute.
    if section_score > 0:
        query_type = "hybrid"
    elif graph_score > 0:
        query_type = "hybrid"
    else:
        query_type = "vector"
    
    state["query_type"] = query_type
    state["intermediate_steps"].append(f"Router: {query_type}")
    
    return state


def vector_rag_agent(state: AgentState) -> AgentState:
    """
    Vector similarity search using ChromaDB embeddings
    """
    if not CHROMADB_READY or chroma_collection is None:
        state["intermediate_steps"].append("Vector RAG: Skipped (knowledge store not available)")
        return state
    
    try:
        count = chroma_collection.count()
        if count == 0:
            state["intermediate_steps"].append("Vector RAG: Skipped (collection is empty)")
            return state
        query_embedding = get_embedding_model().encode([state["query"]])[0]
        query_embedding = list(map(float, query_embedding))
        
        # Search in ChromaDB
        results = chroma_collection.query(
            query_embeddings=[query_embedding],
            n_results=min(5, count),
            include=["documents", "embeddings"],
        )
        
        formatted_results = relevant_vector_documents(state["query"], query_embedding, results)
        
        state["vector_results"] = state.get("vector_results", []) + formatted_results
        state["intermediate_steps"].append(f"Vector RAG: {len(formatted_results)} results")
        
    except Exception as e:
        state["intermediate_steps"].append(f"Vector RAG: Error - {type(e).__name__}")
    
    return state


def graph_rag_agent(state: AgentState) -> AgentState:
    """
    Graph-based queries using Neo4j
    """
    if not NEO4J_CONNECTED:
        state["intermediate_steps"].append("Graph RAG: Skipped (Neo4j not connected)")
        return state
    
    try:
        query_lower = state["query"].lower()
        # Enrich the matched scheme; never fetch arbitrary unrelated graph rows.
        primary = _select_primary_vector_docs(state.get("vector_results", []), max_docs=1)
        scheme_names = [_extract_scheme_name(primary, []).lower()] if primary else []
        scheme_names += _infer_scheme_tokens_from_query(query_lower)
        scheme_names = sorted({name for name in scheme_names if name})
        if not scheme_names:
            state["intermediate_steps"].append("Graph RAG: Skipped (no matching scheme)")
            return state
        
        if "eligibility" in query_lower:
            cypher_query = """
            MATCH (s:Scheme)-[:HAS_ELIGIBILITY]->(e:Eligibility)
            WHERE toLower(s.name) IN $scheme_names
            RETURN s.name as scheme, e.criteria as criteria
            LIMIT 10
            """
            pattern = "Eligibility"
        
        elif "benefit" in query_lower:
            cypher_query = """
            MATCH (s:Scheme)-[:OFFERS]->(b:Benefit)
            WHERE toLower(s.name) IN $scheme_names
            RETURN s.name as scheme, b.name as benefit
            LIMIT 10
            """
            pattern = "Benefits"
        
        elif "document" in query_lower:
            cypher_query = """
            MATCH (s:Scheme)-[:REQUIRES]->(d:Document)
            WHERE toLower(s.name) IN $scheme_names
            RETURN s.name as scheme, d.name as document
            LIMIT 10
            """
            pattern = "Documents"
        
        elif "department" in query_lower:
            cypher_query = """
            MATCH (s:Scheme)-[:MANAGED_BY]->(d:Department)
            WHERE toLower(s.name) IN $scheme_names
            RETURN s.name as scheme, d.name as department
            LIMIT 10
            """
            pattern = "Departments"
        
        else:
            cypher_query = """
            MATCH (s:Scheme)
            WHERE toLower(s.name) IN $scheme_names
            RETURN s.name as name
            LIMIT 5
            """
            pattern = "Schemes"
        
        graph_results = [row for row in query_neo4j(cypher_query, {"scheme_names": scheme_names})
                         if str(row.get("scheme", row.get("name", ""))).lower() in scheme_names]
        state["graph_results"] = state.get("graph_results", []) + graph_results
        state["intermediate_steps"].append(f"Graph RAG: {len(graph_results)} results ({pattern})")
        
    except Exception as e:
        state["intermediate_steps"].append(f"Graph RAG: Error - {type(e).__name__}")
    
    return state


def answer_generation_agent(state: AgentState) -> AgentState:
    """
    Generate final answer using LLM with context from RAG systems
    Synthesizes results from both vector and graph search
    """
    original_query = state.get("original_query", state.get("query", ""))
    requested_sections = _extract_requested_sections(original_query)
    vector_results = state.get("vector_results", [])
    graph_results = state.get("graph_results", [])
    language = state.get("language", "en")
    if not vector_results and not graph_results:
        state["final_answer"] = no_matching_scheme(language)
        state["intermediate_steps"].append("RAG: No sufficiently relevant source found")
        return state

    # Primary path: deterministic RAG-first formatting.
    structured = _format_structured_response(
        query=original_query,
        vector_results=vector_results,
        graph_results=graph_results,
        requested_sections=requested_sections,
        language=language
    )

    if structured in {
        "Information not available in current data.",
        "वर्तमान डेटा में जानकारी उपलब्ध नहीं है।",
    }:
        state["final_answer"] = structured
        state["intermediate_steps"].append("RAG Formatter: Requested information absent from data")
        return state

    has_real_content = "Information not available in current data." not in structured or any(
        line.startswith("- ") for line in structured.splitlines()
    )

    if has_real_content:
        cleaned = _clean_llm_output(structured)
        state["final_answer"] = _clean_llm_output(_translate_output_to_language(cleaned, language))
        state["intermediate_steps"].append("RAG Formatter: Structured answer generated")
        return state

    # Minimal LLM fallback only when RAG extraction is insufficient.
    if not LLM_READY or llm is None:
        state["final_answer"] = _clean_llm_output(_translate_output_to_language(structured, language))
        state["intermediate_steps"].append("RAG Formatter: Limited data, returned raw structured output")
        return state

    context_parts = []
    for i, item in enumerate(vector_results[:2], 1):
        text = item.get("text", str(item)) if isinstance(item, dict) else str(item)
        context_parts.append(f"Doc {i}: {text[:300]}")

    for i, row in enumerate(graph_results[:3], 1):
        if isinstance(row, dict):
            packed = ", ".join([f"{k}: {v}" for k, v in row.items()])
            context_parts.append(f"Graph {i}: {packed}")

    fallback_prompt = f"""Use only the provided RAG context. Keep it short and structured.
Query: {state.get('query', '')}
Required sections: {', '.join(requested_sections)}
Context:
{os.linesep.join(context_parts) if context_parts else 'No context'}

Output plain text only. Include only sections supported by the context.
Omit Documents and Process when their information is absent. Do not add placeholder sections.
If none of the requested information is available, return one plain sentence explaining that."""

    try:
        response = llm.invoke(fallback_prompt)
        cleaned = _clean_llm_output(response.content)
        state["final_answer"] = _clean_llm_output(_translate_output_to_language(cleaned, language))
        state["intermediate_steps"].append("LLM Fallback: Answer generated")
    except Exception as e:
        state["final_answer"] = _clean_llm_output(_translate_output_to_language(structured, language))
        state["intermediate_steps"].append(f"LLM Fallback Error: {type(e).__name__}")

    return state


# ============================================================
# ROUTING LOGIC
# ============================================================

def route_after_router(state: AgentState):
    """Determine which RAG agent to use"""
    qtype = state.get("query_type", "vector")
    
    if qtype == "vector":
        return "vector_rag"
    elif qtype == "graph":
        return "graph_rag"
    elif qtype == "hybrid":
        return "vector_rag"  # Start with vector in hybrid
    else:
        return "vector_rag"


def route_after_vector(state: AgentState):
    """For hybrid queries, continue to graph after vector."""
    if state.get("query_type") == "hybrid":
        return "graph_rag"
    return "answer_generation"


# ============================================================
# BUILD WORKFLOW
# ============================================================

def build_workflow():
    """Compile LangGraph workflow"""
    
    workflow = StateGraph(AgentState)
    
    # Add nodes
    workflow.add_node("router", router_agent)
    workflow.add_node("vector_rag", vector_rag_agent)
    workflow.add_node("graph_rag", graph_rag_agent)
    workflow.add_node("answer_generation", answer_generation_agent)
    
    # Add routing edges
    workflow.add_conditional_edges(
        "router",
        route_after_router,
        {
            "vector_rag": "vector_rag",
            "graph_rag": "graph_rag",
        }
    )
    
    workflow.add_conditional_edges(
        "vector_rag",
        route_after_vector,
        {
            "graph_rag": "graph_rag",
            "answer_generation": "answer_generation"
        }
    )
    
    # Add final edges
    workflow.add_edge("graph_rag", "answer_generation")
    workflow.add_edge("answer_generation", END)
    
    # Set entry point
    workflow.set_entry_point("router")
    
    # Compile
    app = workflow.compile()
    print("[OK] LangGraph workflow compiled")
    return app


# Build and export the graph
graph = None

try:
    graph = build_workflow()
except Exception as e:
    print(f"[ERROR] Failed to build workflow: {type(e).__name__}")


async def run_query(query: str, language: str = "en") -> Dict[str, Any]:
    """
    Run a query through the LangGraph workflow
    
    Args:
        query: User query string
    
    Returns:
        Dict with final_answer and intermediate_steps
    """
    if graph is None:
        return {
            "final_answer": "❌ Workflow not initialized",
            "intermediate_steps": [],
            "query_type": "error"
        }
    
    try:
        language = language if language in ["en", "hi"] else "en"
        retrieval_query = _translate_query_to_english_for_retrieval(query, language)

        # Initialize state
        initial_state = {
            "query": retrieval_query,
            "original_query": query,
            "query_type": "vector",
            "vector_results": [],
            "graph_results": [],
            "final_answer": "",
            "language": language,
            "intermediate_steps": [],
            "messages": []
        }
        
        # Run graph
        result = graph.invoke(initial_state)
        
        return {
            "final_answer": result.get("final_answer", ""),
            "intermediate_steps": result.get("intermediate_steps", []),
            "query_type": result.get("query_type", "unknown")
        }
        
    except Exception as e:
        return {
            "final_answer": f"❌ Error: {type(e).__name__}",
            "intermediate_steps": [f"Error: {type(e).__name__}"],
            "query_type": "error"
        }


# Sync wrapper for async function
def run_query_sync(query: str, language: str = "en") -> Dict[str, Any]:
    """Synchronous wrapper for run_query"""
    if graph is None:
        return {
            "final_answer": "❌ Workflow not initialized",
            "intermediate_steps": [],
            "query_type": "error"
        }
    
    try:
        language = language if language in ["en", "hi"] else "en"
        retrieval_query = _translate_query_to_english_for_retrieval(query, language)

        # Initialize state
        initial_state = {
            "query": retrieval_query,
            "original_query": query,
            "query_type": "vector",
            "vector_results": [],
            "graph_results": [],
            "final_answer": "",
            "language": language,
            "intermediate_steps": [],
            "messages": []
        }
        
        # Run graph (sync invoke)
        result = graph.invoke(initial_state)
        
        return {
            "final_answer": result.get("final_answer", ""),
            "intermediate_steps": result.get("intermediate_steps", []),
            "query_type": result.get("query_type", "unknown"),
            "vector_results_count": len(result.get("vector_results", [])),
            "graph_results_count": len(result.get("graph_results", []))
        }
        
    except Exception as e:
        return {
            "final_answer": f"❌ Error: {type(e).__name__}",
            "intermediate_steps": [f"Error: {type(e).__name__}"],
            "query_type": "error"
        }
