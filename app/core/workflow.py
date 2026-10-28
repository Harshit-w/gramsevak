from app.core.rag_graph import graph_search
from app.core.llm import GroqLLM
from app.core.graph_db import connect_to_neo4j, NEO4J_CONNECTED
from app.config import CHROMA_DB_PATH, CHROMA_COLLECTION_NAME, SCHEME_STORE_PATH
from app.core.scheme_store import select_scheme_collection
from app.core.scheme_relevance import topic_matches, topic_terms
from app.core.scheme_output import clean_scheme_output, scheme_answer_prompt
from pathlib import Path
import re
import os

llm = GroqLLM()

# Share the existing attached collection between vector and keyword retrieval.
chroma_client = None
try:
    if Path(SCHEME_STORE_PATH).is_file():
        from app.core.readonly_scheme_store import ReadOnlySchemeStore
        schemes_collection = ReadOnlySchemeStore(SCHEME_STORE_PATH)
    elif os.getenv("APP_ENV", "development").strip().lower() in {"production", "staging"}:
        raise RuntimeError("Production requires an exported SCHEME_STORE_PATH; Chroma is never opened by the public server.")
    else:
        import chromadb  # Optional development/ingestion dependency only.
        if not (Path(CHROMA_DB_PATH) / "chroma.sqlite3").is_file():
            raise FileNotFoundError("No local ChromaDB knowledge database found.")
        chroma_client = chromadb.PersistentClient(path=CHROMA_DB_PATH)
        schemes_collection = select_scheme_collection(chroma_client, CHROMA_COLLECTION_NAME)
    print(f"[OK] Scheme Assistant connected to knowledge collection "
          f"'{schemes_collection.name}' ({schemes_collection.count()} chunks)")
except Exception as e:
    print(f"[WARN] ChromaDB unavailable for keyword search: {type(e).__name__}")
    schemes_collection = None

# Initialize Neo4j connection for LangGraph support
try:
    connect_to_neo4j()
    print("[OK] Neo4j initialized for LangGraph workflow")
except Exception as e:
    print(f"[WARN] Neo4j initialization failed: {type(e).__name__}")

# Initialize LangGraph (if available)
try:
    from app.core.langgraph_workflow import set_chromadb_collection, run_query_sync
    # Pass ChromaDB collection to LangGraph
    if schemes_collection:
        set_chromadb_collection(schemes_collection)
        print("[OK] LangGraph agents configured")
    LANGGRAPH_AVAILABLE = True
except Exception as e:
    print(f"[WARN] LangGraph not available: {type(e).__name__}")
    LANGGRAPH_AVAILABLE = False


def warmup_scheme_assistant():
    """Prepare existing knowledge/model/index at startup; do not call the LLM."""
    keyword_ready = schemes_collection is not None
    vector_ready = False
    if keyword_ready and LANGGRAPH_AVAILABLE:
        try:
            from app.core.langgraph_workflow import warmup_vector_search
            vector_ready = warmup_vector_search()
        except Exception as exc:
            print(f"[WARN] Scheme Assistant vector warmup failed: {type(exc).__name__}")
    return {"status": "ready" if vector_ready else ("degraded" if keyword_ready else "unavailable"),
            "vector_ready": vector_ready, "keyword_ready": keyword_ready}


# -------------------------
# Detect Hindi
# -------------------------
def detect_hindi(text):
    """Detect if text contains Devanagari script (Hindi) or Hinglish patterns."""
    # Check for Devanagari script first
    if any('\u0900' <= ch <= '\u097F' for ch in text):
        return True
    
    # Check for Hinglish patterns (Roman script Hindi)
    text_lower = text.lower()
    hinglish_patterns = [
        r'\b(kya|hai|hain|main|mujhe|tumhe|usko|inhe|unhe|mera|tera|uska|apka)\b',
        r'\b(kaise|kaisa|kaisi|kahan|kab|kitna|kitni|kitne|kaun|konsa)\b',
        r'\b(aur|lekin|par|tab|jab|agar|to|na|nahi|bilkul|bilkuli)\b',
        r'\b(kar|le|de|do|dena|lena|ana|jana|banana|chalna)\w*\b',
        r'\b(tha|the|thi|thaa)\b',  # Past tense
        r'\b(ta|te|ti|taa)\b',  # Hindi verb endings
        r'\b(bna|skta|skti|ske|sakta|sakti|sake)\w*\b',
        r'\b(job|card|scheme|yojana|labharthee|sarkaari|sarkari)\b',
    ]
    
    # Count Hinglish pattern matches
    hinglish_matches = 0
    for pattern in hinglish_patterns:
        matches = re.findall(pattern, text_lower)
        hinglish_matches += len(matches)
    
    # If multiple Hinglish patterns found, treat as Hindi
    return hinglish_matches >= 1


# -------------------------
# Greeting detection
# -------------------------
def is_general_query(query):
    """Check if query is a general greeting."""
    q = query.strip()
    
    # Check for Devanagari greetings FIRST (before .lower() which doesn't work on Devanagari)
    hindi_greetings = ["नमस्ते", "नमस्कार", "हेलो", "हाय", "सलाम"]
    if any(greeting in q for greeting in hindi_greetings):
        return True
    
    # Then check for English greetings
    q_lower = q.lower()
    english_greetings = ["hi", "hello", "hey", "hii", "namaste"]
    return q_lower.strip("!?., \t\n") in english_greetings


# -------------------------
# Normalize query
# -------------------------
def normalize_query(query):
    """Normalize and standardize query for better matching."""
    q = query.lower().strip()

    fixes = {
        # English typos
        "benifits": "benefits",
        "eligiblity": "eligibility",
        
        # Devanagari Hindi - Scheme Names
        "मधुमक्खी पालन": "beekeeping",
        "मधुमक्खी": "beekeeping",
        "नल जल": "nal jal tap water supply",
        "नल जल योजना": "nal jal tap water supply scheme",
        "जल जल": "water jal jal supply",
        "जल योजना": "water supply scheme",
        "फसल बीमा": "pmfby fasal bima crop insurance",
        "फसल": "crop",
        "शिक्षा": "education scholarship",
        "छात्र": "education scholarship",
        "छात्रवृत्ति": "education scholarship",
        "स्कूल": "education",
        "कॉलेज": "education",
        "मनरेगा": "mgnrega employment",
        "मगरेगा": "mgnrega employment",
        "पीएम किसान": "pm kisan farmer",
        "प्रधानमंत्री किसान": "pm kisan farmer",
        "किसान": "farmer kisan",
        "कृषि": "agriculture farmer",
        "बागवानी": "horticulture",
        "पेंशन": "pension",
        
        # Devanagari Hindi - Common words to remove/replace
        "योजना": "scheme",  # Keep for matching but normalized
        "लाभ": "benefits",
        "लभार्थी": "benefits eligibility",
        "लाभार्थी": "benefits eligibility",
        "मुझे": "",  # Skip - first person marker
        "आपको": "",  # Skip - to you
        "किसी": "",  # Skip - any/some
        "कौन": "",  # Skip - which/who
        "कोई": "",  # Skip - any/some
        "से संबंधित": "",  # Skip - related to
        "के बारे में": "",  # Skip - about
        "के क्या": "",  # Skip - what about
        "हैं": "",  # Skip - are
        "है": "",  # Skip - is
        "हो": "",  # Skip - be
        
        # Hinglish (Roman script Hindi)
        "job card": "mgnrega employment jobcard",
        "jobcard": "mgnrega employment",
        "jal jal": "water jal jal supply",
        "water supply": "water jal jal supply",
        "kaise": "",  # Skip filler
        "kaisa": "",  # Skip filler
        "kya": "",    # Skip filler  
        "kab": "",    # Skip filler
        "kahan": "",  # Skip filler
        "konsa": "",  # Skip filler
        "bna skta": "obtain get",
        "bana sakta": "obtain get",
        "bna sakti": "obtain get",
        "banana hai": "obtain get",
        "bnae": "get",
        "bnaw": "get",
        "bnaane": "obtain",
        "labharthee": "benefits eligibility",
        "labh": "benefits",
        "labharth": "benefits",
        "sahayta": "support benefits",
        "mgnrega": "mgnrega employment",
        "pm kisan": "pm kisan farmer",
        "prad mantri kisan": "pm kisan farmer",
        
        # Common words
        "scholarship": "education scholarship",
        "educational": "education",
        "student": "education scholarship",
        "university": "education",
    }

    for k, v in fixes.items():
        q = q.replace(k, v)
    
    # Remove extra spaces
    q = " ".join(q.split())

    return q


# -------------------------
# Keyword Search (No Semantic)
# -------------------------
def keyword_search(query):
    """Search ChromaDB using smart keyword matching with relevance scoring."""
    if not schemes_collection:
        return []
    if not topic_terms(query):
        return []
    
    try:
        # Get all documents from collection
        results = schemes_collection.get()
        all_docs = results.get("documents", [])
        
        query_lower = query.lower()
        # Remove punctuation from query for keyword extraction
        query_cleaned = ''.join(c if c.isalnum() or c.isspace() else ' ' for c in query_lower)
        keywords = query_cleaned.split()
        
        # Filter out generic/filler words (less aggressive filtering)
        generic_words = {'can', 'get', 'any', 'there', 'please', 'help', 'tell', 'know', 
                         'is', 'are', 'was', 'be', 'in', 'on', 'at', 'to', 'from', 'for', 
                         'the', 'a', 'an', 'i', 'me', 'my', 'you', 'your', 'he', 'she', 'it', 'we', 'they', 'jal', 'scheme'}
        important_keywords = [kw for kw in keywords if len(kw) > 2 and kw not in generic_words]
        
        # Domain-specific keywords get higher weight
        domain_keywords = {'crop', 'insurance', 'employment', 'worker', 'education', 'scholarship',
                          'farmer', 'agriculture', 'beekeeping', 'horticulture', 'financial',
                          'support', 'subsidy', 'pm', 'kisan', 'mgnrega', 'pension', 'health',
                          'irrigation', 'water', 'jal', 'supply'}
        
        # Check for special domain queries that need exact matching
        has_water_keywords = any(kw in ['water', 'jal', 'supply'] for kw in keywords)
        has_employment_keywords = any(kw in ['employment', 'mgnrega', 'job', 'card', 'jobcard'] for kw in keywords)
        has_insurance_keywords = any(kw in ['insurance', 'pmfby', 'fasal', 'bima'] for kw in keywords)

        if has_insurance_keywords:
            query_intent = "insurance"
        elif has_water_keywords:
            query_intent = "water"
        elif has_employment_keywords:
            query_intent = "employment"
        else:
            query_intent = "general"
        
        # Score documents by relevance
        scored_docs = []
        
        for idx, doc in enumerate(all_docs):
            if not isinstance(doc, str) or not topic_matches(query, doc):
                continue
            doc_lower = doc.lower()
            doc_start = doc_lower[:600]  # Check first 600 chars for scheme type
            
            # Get scheme name from doc start (usually in first 50 chars)
            first_line = doc_start.split('\n')[0][:100] if '\n' in doc_start else doc_start[:100]
            
            # Calculate relevance score
            score = 0
            
            # HEAVY PENALTY for comparison documents
            is_comparison = "[scheme: comparison]" in doc_start or ("vs" in doc_start and "scheme" in doc_start[:100])
            if is_comparison:
                continue  # Skip comparison docs entirely
            
            # Intent-gated scoring: for known intents, skip unrelated docs completely.
            if query_intent == "water":
                if any(w in doc_lower for w in ['nal jal', 'tap water', 'jal jeevan mission']):
                    score = 5000
                elif any(w in doc_lower for w in ['krishi sinchai', 'sinchai', 'irrigation']):
                    score = 4200
                elif any(w in doc_lower for w in ['water', 'jal', 'supply', 'piped water', 'drinkable water']):
                    score = 3200
                else:
                    continue

            elif query_intent == "employment":
                if any(w in doc_lower for w in ['mgnrega', 'nrega', 'job card', 'employment', 'wage']):
                    score = 3500
                else:
                    continue

            elif query_intent == "insurance":
                if any(w in doc_lower for w in ['pmfby', 'fasal bima', 'crop insurance', 'insurance', 'premium']):
                    score = 3500
                else:
                    continue
            
            # Priority 0: If we have important keywords, score based on those
            if query_intent == "general" and important_keywords and score == 0:
                # Check for exact phrase match first (normalized)
                phrase_match = " ".join(important_keywords)
                if phrase_match in doc_lower:
                    score += 1500  # Very high score for exact phrase match
                
                # Score each important keyword found
                for kw in important_keywords:
                    if kw in doc_start:
                        # Domain keywords get 300 points, others get 200
                        weight = 300 if kw in domain_keywords else 200
                        score += weight
                    elif kw in doc_lower:
                        score += 80   # Lower weight if found later in doc
                
                # Bonus for matching all important keywords in start (all scheme types)
                if len(important_keywords) > 0:
                    important_found_start = [kw for kw in important_keywords if kw in doc_start]
                    if len(important_found_start) == len(important_keywords):
                        score += 1000  # All important keywords in start
                    elif len(important_found_start) >= 1:
                        # Give points for partial matches
                        score += len(important_found_start) * 200
            elif query_intent == "general":
                # Fallback: no important keywords identified, use all keywords
                if score == 0:
                    keywords_in_start = sum(1 for kw in keywords if kw in doc_start)
                    score += keywords_in_start * 20  # Higher baseline for fallback
            
            if score > 0:
                scored_docs.append((score, doc, idx))
        
        # Sort by score (highest first), then by document index (highest first) to prefer later docs in ties
        if scored_docs:
            scored_docs.sort(reverse=True, key=lambda x: (x[0], x[2]))
            return [scored_docs[0][1]]
        
        return []
    except Exception as e:
        print(f"⚠ Keyword search error: {type(e).__name__}")
        return []


# -------------------------
# Routing
# -------------------------
def route_query(query):
    """Route query to appropriate search method.
    
    Note: Using keyword search for all queries for consistency and reliability.
    ChromaDB has complete scheme data prefer retrieval from CromaDB then if data is not founf then to go to Neo4j relationships .
    """
    return "keyword"


# -------------------------
# 🔥 Split multiple schemes
# -------------------------
def split_schemes(doc):
    """Split document into separate scheme sections."""
    parts = doc.split("Scheme:")

    schemes = []

    for p in parts:
        p = p.strip()
        if len(p) > 50:
            schemes.append("Scheme: " + p)

    return schemes


# -------------------------
# Get Context (CLEAN + SPLIT)
# -------------------------
def get_context(query):
    """Retrieve and clean context from RAG systems."""
    try:
        normalized = normalize_query(query)
        route = route_query(normalized)

        if route == "graph":
            context = graph_search(normalized)
        else:
            # Use keyword search instead of semantic search
            context = keyword_search(normalized)

        if isinstance(context, str):
            context = [context]

        all_schemes = []

        for doc in context:
            if not doc:
                continue
            # Preserve source headings and bullets for the keyword fallback UI.
            doc = "\n".join(" ".join(line.split()) for line in doc.splitlines()).strip()
            all_schemes.append(doc)

        # Return only one result
        return all_schemes[:1], route
    except Exception as e:
        print(f"❌ Error in get_context: {type(e).__name__}")
        return [], "error"


# -------------------------
# Generate answer per scheme
# -------------------------
def generate_answer_per_doc(doc, is_hindi, query=""):
    """Generate a focused, source-grounded answer with a readable source fallback."""
    try:
        answer = llm.invoke(scheme_answer_prompt(doc, query, is_hindi))
        cleaned = clean_scheme_output(answer)
        if cleaned:
            return cleaned
    except Exception as exc:
        print(f"[WARN] Scheme answer generation unavailable: {type(exc).__name__}")
    return clean_scheme_output(doc)


# -------------------------
# FINAL WORKFLOW
# -------------------------

def run_langgraph_workflow(query, force_language=None):
    """
    NEW: Run query through LangGraph multi-agent system.
    Uses vector + graph RAG for enhanced results.
    
    Returns a result compatible with run_workflow format.
    """
    if not LANGGRAPH_AVAILABLE:
        return None
    
    try:
        if force_language in ["en", "hi"]:
            selected_language = force_language
        else:
            selected_language = "hi" if detect_hindi(query) else "en"

        result = run_query_sync(query, language=selected_language)
        if result.get("query_type") == "error" or not (
            result.get("vector_results_count", 0) or result.get("graph_results_count", 0)
        ):
            return None
        
        return {
            "query": query,
            "route": result.get("query_type", "hybrid"),
            "context": [],
            "final_answer": result.get("final_answer", ""),
            "intermediate_steps": result.get("intermediate_steps", []),
            "vector_results_count": result.get("vector_results_count", 0),
            "graph_results_count": result.get("graph_results_count", 0),
            "langgraph_used": True
        }
    except Exception as e:
        print(f"⚠ LangGraph workflow error: {type(e).__name__}")
        return None


def run_workflow(query, force_language=None, use_langgraph=True):
    """
    Main workflow orchestrator.
    Processes user query through Multi-Agent LangGraph system.
    
    Args:
        query: User query string
        force_language: Force output language ("en" or "hi"). If None, auto-detects.
        use_langgraph: If True (default), uses LangGraph multi-agent system. If False, falls back to keyword search.
    """
    try:
        if not query or not isinstance(query, str):
            return {
                "query": query,
                "route": "error",
                "context": [],
                "final_answer": "Invalid query. Please provide a text query.",
                "error": True
            }

        # Check for greetings first (before language detection for performance)
        if is_general_query(query):
            is_hindi = detect_hindi(query) if force_language is None else (force_language == "hi")
            greeting_answer = (
                "[OK] नमस्ते! \nआप किसी भी सरकारी योजना के बारे में पूछ सकते हैं।"
                if is_hindi else
                "[OK] Hello! How are you.\nYou can ask me about any Uttarakhand Government scheme."
            )
            return {
                "query": query,
                "route": "general",
                "context": [],
                "final_answer": greeting_answer
            }

        # 🔥 PRIMARY: Try LangGraph multi-agent system (default)
        if use_langgraph and LANGGRAPH_AVAILABLE:
            print("[LANGGRAPH] Using Multi-Agent Workflow")
            lg_result = run_langgraph_workflow(query, force_language)
            if lg_result and lg_result.get("final_answer"):
                return lg_result

        # Fallback: Use keyword search if LangGraph unavailable or fails
        print("[WARN] Falling back to Keyword Search")
        
        # 🔥 Use forced language if provided, otherwise auto-detect
        if force_language in ["en", "hi"]:
            is_hindi = (force_language == "hi")
        else:
            is_hindi = detect_hindi(query)

        # -------------------------
        # Get schemes via keyword search
        # -------------------------
        context, route = get_context(query)

        if not context:
            return {
                "query": query,
                "route": route,
                "context": [],
                "final_answer": (
                    "❌ खेद है, कोई प्रासंगिक योजना नहीं मिली। कृपया अपनी प्रश्न को पुनः निरूपित करें।"
                    if is_hindi else
                    "❌ No relevant scheme found. Please rephrase your query."
                )
            }

        # -------------------------
        # Generate answers
        # -------------------------
        answers = []

        for doc in context:
            ans = generate_answer_per_doc(doc, is_hindi, query=query)
            answers.append(ans)

        # -------------------------
        # FINAL OUTPUT (from keyword search)
        # -------------------------
        final_answer = "\n---\n".join(answers)

        return {
            "query": query,
            "route": route,
            "context": context,
            "final_answer": final_answer,
            "langgraph_used": False
        }
    except Exception as e:
        error_msg = f"[ERROR] Workflow error: {type(e).__name__}"
        print(error_msg)
        return {
            "query": query,
            "route": "error",
            "context": [],
            "final_answer": error_msg,
            "error": True
        }
