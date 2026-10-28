"""
Neo4j Graph Database Setup and Operations
Manages knowledge graph for government schemes
"""

from neo4j import GraphDatabase
from app.config import NEO4J_URI, NEO4J_USER, NEO4J_PASSWORD

# Connection status
_driver = None
NEO4J_CONNECTED = False


def connect_to_neo4j():
    """Initialize Neo4j connection"""
    global _driver, NEO4J_CONNECTED
    
    if not NEO4J_URI or not NEO4J_USER or not NEO4J_PASSWORD:
        print("[WARN] Neo4j credentials not configured in .env")
        NEO4J_CONNECTED = False
        return False
    
    try:
        _driver = GraphDatabase.driver(
            NEO4J_URI,
            auth=(NEO4J_USER, NEO4J_PASSWORD)
        )
        
        # Test connection
        with _driver.session() as session:
            result = session.run("RETURN 1 AS test")
            result.single()
        
        print("[OK] Connected to Neo4j successfully")
        NEO4J_CONNECTED = True
        return True
        
    except Exception as e:
        print(f"[ERROR] Neo4j connection failed: {type(e).__name__}")
        NEO4J_CONNECTED = False
        return False


def get_driver():
    """Get Neo4j driver instance"""
    global _driver, NEO4J_CONNECTED
    
    if _driver is None:
        connect_to_neo4j()
    
    return _driver if NEO4J_CONNECTED else None


def query_neo4j(cypher_query: str, parameters: dict = None):
    """
    Execute Cypher query against Neo4j
    
    Args:
        cypher_query: Cypher query string
        parameters: Query parameters
    
    Returns:
        List of records or empty list if error
    """
    if not NEO4J_CONNECTED:
        return []
    
    try:
        driver = get_driver()
        if not driver:
            return []
        
        with driver.session() as session:
            result = session.run(cypher_query, parameters or {})
            return [dict(record) for record in result]
    
    except Exception as e:
        print(f"[ERROR] Query error: {type(e).__name__}")
        return []


def get_scheme_eligibility(scheme_name: str):
    """Get eligibility criteria for a scheme"""
    query = """
    MATCH (s:Scheme {name: $scheme_name})-[:HAS_ELIGIBILITY]->(e:Eligibility)
    RETURN e.criteria as eligibility
    """
    return query_neo4j(query, {"scheme_name": scheme_name})


def get_scheme_benefits(scheme_name: str):
    """Get benefits offered by a scheme"""
    query = """
    MATCH (s:Scheme {name: $scheme_name})-[:OFFERS]->(b:Benefit)
    RETURN b.name as benefit
    """
    return query_neo4j(query, {"scheme_name": scheme_name})


def get_scheme_documents(scheme_name: str):
    """Get required documents for a scheme"""
    query = """
    MATCH (s:Scheme {name: $scheme_name})-[:REQUIRES]->(d:Document)
    RETURN d.name as document
    """
    return query_neo4j(query, {"scheme_name": scheme_name})


def get_scheme_department(scheme_name: str):
    """Get department managing a scheme"""
    query = """
    MATCH (s:Scheme {name: $scheme_name})-[:MANAGED_BY]->(d:Department)
    RETURN d.name as department
    """
    return query_neo4j(query, {"scheme_name": scheme_name})


def get_all_schemes():
    """Get all schemes in the graph"""
    query = "MATCH (s:Scheme) RETURN s.name as name LIMIT 50"
    return query_neo4j(query)


def get_graph_stats():
    """Get graph statistics"""
    stats = {}
    
    queries = {
        "schemes": "MATCH (s:Scheme) RETURN COUNT(s) as count",
        "departments": "MATCH (d:Department) RETURN COUNT(d) as count",
        "eligibility": "MATCH (e:Eligibility) RETURN COUNT(e) as count",
        "benefits": "MATCH (b:Benefit) RETURN COUNT(b) as count",
        "documents": "MATCH (d:Document) RETURN COUNT(d) as count",
        "relationships": "MATCH ()-[r]->() RETURN COUNT(r) as count"
    }
    
    for key, query in queries.items():
        result = query_neo4j(query)
        stats[key] = result[0]["count"] if result else 0
    
    return stats


def close_neo4j():
    """Close Neo4j connection"""
    global _driver
    if _driver:
        _driver.close()
        print("Neo4j connection closed")
