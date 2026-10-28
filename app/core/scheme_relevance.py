"""Reject unrelated retrieval candidates before Scheme Assistant generation."""

import math
import re


RETRIEVAL_VERSION = "scheme-relevance-v1"
MIN_VECTOR_SIMILARITY = 0.4

# Locations alone, section labels and conversational filler do not identify a
# scheme topic. Match the remaining subject words rather than generic headings.
_FILLER = set("""a an the and or of for from in on at to with by about as is are was were be been
do does did can could would should will i me my we our you your it its this that these those
what which who how when where why tell show give get need want please know explain more
any all some available related regarding information detail details scheme schemes yojana
government state central india indian uttarakhand benefit benefits subsidy subsidies grant grants
financial support assistance eligibility eligible criteria objective purpose aim document documents
required requirement requirements process procedure application apply applying step steps only
provide provides provided much many start starting grow growing also there here""".split())
_ALIASES = {"farming": "farm", "farmer": "farm", "farmers": "farm", "cultivation": "farm",
            "agricultural": "agriculture", "educational": "education"}


def _words(text):
    text = re.sub(r"\bpm[_ -]?kisan\b", "pm kisan", str(text).lower())
    words = set()
    for word in re.findall(r"[^\W_]+", text):
        if len(word) < 2:
            continue
        word = _ALIASES.get(word, word)
        if len(word) > 5 and word.endswith("ies"):
            word = word[:-3] + "y"
        elif len(word) > 4 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        words.add(word)
    return words


_FILLER = _words(" ".join(_FILLER))


def topic_terms(query):
    return _words(query) - _FILLER


def topic_matches(query, document):
    terms = topic_terms(query)
    if not terms:
        return False
    matched = len(terms & _words(document))
    # Short queries must match every subject word: e.g. 'health insurance' must
    # not match crop insurance just because both contain 'insurance'.
    required = len(terms) if len(terms) <= 3 else math.ceil(len(terms) * 0.6)
    return matched >= required


def cosine_similarity(left, right):
    try:
        if len(left) != len(right) or not len(left):
            return -1.0
        a, b = [float(n) for n in left], [float(n) for n in right]
        if not all(math.isfinite(n) for n in [*a, *b]):
            return -1.0
        norm = math.sqrt(math.fsum(n * n for n in a) * math.fsum(n * n for n in b))
        return math.fsum(x * y for x, y in zip(a, b)) / norm if norm else -1.0
    except (TypeError, ValueError, OverflowError):
        return -1.0


def relevant_vector_documents(query, embedding, results):
    """Use cosine similarity, independent of the Chroma collection's metric."""
    documents = results.get("documents")
    embeddings = results.get("embeddings")
    if documents is None or embeddings is None or not len(documents) or not len(embeddings):
        return []
    if documents[0] is None or embeddings[0] is None:
        return []
    selected = []
    for document, vector in zip(documents[0], embeddings[0]):
        if (isinstance(document, str) and topic_matches(query, document)
                and cosine_similarity(embedding, vector) >= MIN_VECTOR_SIMILARITY
                and document not in selected):
            selected.append(document)
    return selected


def no_matching_scheme(language="en"):
    if language == "hi":
        return "उपलब्ध दस्तावेज़ों में इस प्रश्न से संबंधित योजना नहीं मिली। कृपया योजना या विषय स्पष्ट करें। सामान्य प्रश्नों के लिए Web Based Assistant का उपयोग करें।"
    return "I couldn't find a relevant scheme for that question in the available documents. Please specify a scheme or topic, or use Web Based Assistant for general questions."
