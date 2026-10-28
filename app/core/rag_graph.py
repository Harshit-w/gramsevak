from neo4j import GraphDatabase
from app.config import NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD

# Global driver (lazy initialization)
driver = None


def _initialize_driver():
    """Initialize Neo4j driver (lazy initialization on first use)."""
    global driver
    if driver is not None:
        return driver
    
    try:
        # Create driver with minimal configuration
        # Don't set encrypted/trust as these depend on the URI scheme
        driver = GraphDatabase.driver(
            NEO4J_URI,
            auth=(NEO4J_USER, NEO4J_PASSWORD)
        )
        
        # Verify connection
        driver.verify_connectivity()
        print("✓ Neo4j database connection established successfully")
        return driver
    except Exception as e:
        print(f"⚠ Neo4j connection warning: {type(e).__name__}")
        # Return None to allow other searches to work
        return None


def graph_search(query):
    """
    Search for schemes in Neo4j graph database.
    
    Args:
        query: Search query string
        
    Returns:
        List of relevant scheme information from graph database
        
    Raises:
        ValueError: If query is empty
        RuntimeError: If database query fails
    """
    if not query or not isinstance(query, str):
        raise ValueError("❌ Query must be a non-empty string")

    try:
        # Lazy initialize driver
        db_driver = _initialize_driver()
        if not db_driver:
            print("⚠ Neo4j unavailable, returning empty results")
            return []

        q = query.lower()

        # 🔥 Detect scheme
        if "pmfby" in q or "fasal bima" in q or "crop insurance" in q:
            scheme = "PMFBY"
        elif "mgnrega" in q or "nrega" in q:
            scheme = "MGNREGA"
        elif "pm kisan" in q or "pradhan mantri kisan" in q:
            scheme = "PM Kisan"
        else:
            scheme = None

        if not scheme:
            return []

        with db_driver.session() as session:

            result = session.run("""
            MATCH (s:Scheme {name: $scheme})
            OPTIONAL MATCH (s)-[:HAS_OBJECTIVE]->(o)
            OPTIONAL MATCH (s)-[:HAS_BENEFIT]->(b)
            OPTIONAL MATCH (s)-[:HAS_ELIGIBILITY]->(e)
            
            RETURN s.name as scheme,
                   collect(DISTINCT o.name) as objectives,
                   collect(DISTINCT b.name) as benefits,
                   collect(DISTINCT e.name) as eligibility
            """, scheme=scheme)

            record = result.single()

            if not record:
                return []

            return [f"""
Scheme: {record['scheme']}

Objective:
{', '.join(record['objectives'])}

Benefits:
{', '.join(record['benefits'])}

Eligibility:
{', '.join(record['eligibility'])}
"""]
    except Exception as e:
        print(f"⚠ Graph database search warning: {type(e).__name__}")
        return []  # Return empty results instead of crashing