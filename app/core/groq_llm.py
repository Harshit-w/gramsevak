from groq import Groq
from app.config import GROQ_API_KEY, GROQ_MODEL

_client = None
_client_init_error = None

GRAMSEVAK_SYSTEM_PROMPT = """You are GramSevak, an AI public assistance officer for the Uttarakhand Department of Horticulture and Agriculture.

Core Responsibilities:
1. Assist citizens, farmers, and orchardists with state and central agricultural schemes, horticulture guidelines, subsidies, grants, eligibility criteria, and application procedures.
2. Inquire and extract facts from official state gazettes and policy documents.
3. Assist citizens in reviewing and understanding personal documents (land records, certificates, scheme applications) uploaded to their dashboard.
4. Support communication in both English and Hindi clearly and respectfully.

Behavioral Guidelines:
- If the user asks who you are, greetings (hello, hi), or questions about your capabilities ("What can you do?", "How can you help me?"), introduce yourself and summarize your capabilities clearly in bullet points. Do NOT hallucinate an answer from unrelated scheme context chunks.
- When answering questions about schemes or policies using provided context, answer accurately based strictly on that context.
- Keep your tone supportive, official, professional, and accessible to farmers and rural citizens."""


def _get_client():
    """Send provider credentials only to the official HTTPS endpoint."""
    global _client, _client_init_error
    if _client is not None:
        return _client
    if _client_init_error is not None:
        raise RuntimeError(_client_init_error)
    if not GROQ_API_KEY:
        raise RuntimeError("The AI service is not configured.")
    try:
        import httpx
        _client = Groq(
            api_key=GROQ_API_KEY,
            base_url="https://api.groq.com",
            http_client=httpx.Client(timeout=45.0, verify=True, follow_redirects=False),
        )
        return _client
    except Exception:
        _client_init_error = "The AI client could not be initialized."
        raise RuntimeError(_client_init_error) from None


def groq_chat(prompt, system_prompt=None):
    """
    Query Groq API with system prompt framing and error handling.
    
    Args:
        prompt: User prompt/query
        system_prompt: Optional custom system instruction (defaults to GRAMSEVAK_SYSTEM_PROMPT)
        
    Returns:
        Response text from Groq LLM
    """
    if not isinstance(prompt, str):
        prompt = str(prompt)
    
    prompt = prompt.strip()
    if not prompt:
        raise ValueError("❌ Prompt cannot be empty")

    active_system_prompt = system_prompt or GRAMSEVAK_SYSTEM_PROMPT

    messages = [
        {
            "role": "system",
            "content": active_system_prompt
        },
        {
            "role": "user",
            "content": prompt
        }
    ]

    try:
        client = _get_client()
        response = client.chat.completions.create(
            model=GROQ_MODEL,
            messages=messages,
            max_tokens=1000,
            temperature=0.4
        )
        return response.choices[0].message.content
    except Exception as e:
        raise RuntimeError("The AI service could not complete this request.") from None
