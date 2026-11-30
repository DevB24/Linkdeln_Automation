"""Skill, title and city vocabularies shared by the requirement parser, search and scorer."""

import re
from functools import lru_cache
from typing import Dict, Iterable, List, Optional, Tuple

SKILL_ALIASES: Dict[str, List[str]] = {
    "Python": ["python"],
    "Java": ["java"],
    "JavaScript": ["javascript"],
    "TypeScript": ["typescript"],
    "Go": ["golang"],
    "C++": ["c++", "cpp"],
    "C#": ["c#"],
    ".NET": [".net", "dotnet"],
    "SQL": ["sql", "mysql", "postgresql", "postgres"],
    "React": ["react", "react.js", "reactjs"],
    "Node.js": ["node.js", "nodejs"],
    "Django": ["django"],
    "FastAPI": ["fastapi"],
    "Flask": ["flask"],
    "Spring Boot": ["spring boot", "springboot"],
    "Machine Learning": ["machine learning", "ml"],
    "Deep Learning": ["deep learning"],
    "Generative AI": ["generative ai", "genai", "gen ai", "gen-ai"],
    "LLMs": ["llm", "llms", "large language model", "large language models"],
    "RAG": ["rag", "retrieval-augmented", "retrieval augmented"],
    "LangChain": ["langchain"],
    "LlamaIndex": ["llamaindex", "llama index", "llama-index"],
    "NLP": ["nlp", "natural language processing"],
    "Computer Vision": ["computer vision", "opencv"],
    "Prompt Engineering": ["prompt engineering"],
    "PyTorch": ["pytorch"],
    "TensorFlow": ["tensorflow", "keras"],
    "Scikit-Learn": ["scikit-learn", "scikit learn", "sklearn"],
    "Pandas": ["pandas"],
    "NumPy": ["numpy"],
    "Hugging Face": ["hugging face", "huggingface", "transformers"],
    "Vector Databases": [
        "vector database", "vector databases", "vector db", "vector store",
        "pinecone", "faiss", "milvus", "weaviate", "chromadb", "qdrant", "pgvector",
    ],
    "FAISS": ["faiss"],
    "Pinecone": ["pinecone"],
    "Milvus": ["milvus"],
    "Weaviate": ["weaviate"],
    "MLOps": ["mlops", "ml ops", "llmops"],
    "MLflow": ["mlflow"],
    "Airflow": ["airflow"],
    "Kubeflow": ["kubeflow"],
    "Docker": ["docker"],
    "Kubernetes": ["kubernetes", "k8s"],
    "CI/CD": ["ci/cd", "cicd", "ci-cd", "continuous integration", "github actions", "jenkins"],
    "Git": ["git", "github", "gitlab"],
    "AWS": ["aws", "amazon web services"],
    "SageMaker": ["sagemaker"],
    "GCP": ["gcp", "google cloud"],
    "Vertex AI": ["vertex ai", "vertexai"],
    "Azure": ["azure"],
    "Spark": ["spark", "pyspark"],
    "Time Series Forecasting": ["time series", "time-series", "forecasting"],
    "Feature Engineering": ["feature engineering"],
    "Data Pipelines": ["data pipeline", "data pipelines", "etl"],
    "Microservices": ["microservices", "microservice"],
    "REST APIs": ["rest api", "rest apis", "restful"],
    "Terraform": ["terraform"],
    "Linux": ["linux"],
    "Statistics": ["statistics", "statistical"],
    "Power BI": ["power bi", "powerbi"],
    "Tableau": ["tableau"],
}

# (keywords found in the JD title, LinkedIn titles to search), first match wins
TITLE_FAMILIES: List[Tuple[Tuple[str, ...], List[str]]] = [
    (
        ("machine learning", "ml engineer", "mlops", "ai engineer", "ai/ml", "genai", "generative ai"),
        ["Machine Learning Engineer", "ML Engineer", "AI Engineer", "Generative AI Engineer",
         "MLOps Engineer", "Data Scientist"],
    ),
    (("data scientist", "data science"), ["Data Scientist", "Machine Learning Engineer", "Applied Scientist"]),
    (("data engineer",), ["Data Engineer", "Big Data Engineer", "Analytics Engineer", "ETL Developer"]),
    (("data analyst", "business analyst"), ["Data Analyst", "Business Analyst", "BI Developer"]),
    (("backend", "back-end", "back end"), ["Backend Engineer", "Backend Developer", "Software Engineer"]),
    (("frontend", "front-end", "front end", "react"), ["Frontend Engineer", "Frontend Developer", "React Developer"]),
    (("full stack", "fullstack", "full-stack"), ["Full Stack Developer", "Full Stack Engineer", "Software Engineer"]),
    (("devops", "site reliability", "sre", "platform engineer"),
     ["DevOps Engineer", "Site Reliability Engineer", "Platform Engineer", "Cloud Engineer"]),
    (("qa ", "sdet", "test automation", "quality assurance"), ["QA Engineer", "SDET", "Test Automation Engineer"]),
    (("android", "ios", "mobile"), ["Mobile Developer", "Android Developer", "iOS Developer"]),
]

KNOWN_CITIES = [
    "Ahmedabad", "Gandhinagar", "Vadodara", "Surat", "Rajkot", "Bangalore", "Bengaluru", "Hyderabad",
    "Pune", "Mumbai", "Navi Mumbai", "Thane", "Delhi-NCR", "New Delhi", "Delhi", "Gurugram", "Gurgaon",
    "Noida", "Chennai", "Kolkata", "Jaipur", "Indore", "Bhopal", "Kochi", "Coimbatore", "Chandigarh",
    "Mohali", "Thiruvananthapuram", "Trivandrum", "Bhubaneswar", "Nagpur", "Mysuru", "Mysore",
    "Lucknow", "Visakhapatnam",
]

CITY_ALIASES: Dict[str, List[str]] = {
    "bangalore": ["bangalore", "bengaluru"],
    "bengaluru": ["bangalore", "bengaluru"],
    "gurugram": ["gurugram", "gurgaon"],
    "gurgaon": ["gurugram", "gurgaon"],
    "delhi-ncr": ["delhi", "gurugram", "gurgaon", "noida", "ghaziabad", "faridabad", "ncr"],
    "delhi": ["delhi"],
    "mumbai": ["mumbai", "bombay"],
    "chennai": ["chennai", "madras"],
    "kolkata": ["kolkata", "calcutta"],
    "thiruvananthapuram": ["thiruvananthapuram", "trivandrum"],
    "kochi": ["kochi", "cochin"],
    "mysuru": ["mysuru", "mysore"],
    "vadodara": ["vadodara", "baroda"],
}

NEARBY_CITIES: Dict[str, List[str]] = {
    "ahmedabad": ["Gandhinagar", "Vadodara"],
    "gandhinagar": ["Ahmedabad"],
    "vadodara": ["Ahmedabad", "Anand"],
    "surat": ["Vadodara", "Ahmedabad"],
    "bangalore": ["Mysuru"],
    "bengaluru": ["Mysuru"],
    "pune": ["Mumbai"],
    "mumbai": ["Pune", "Navi Mumbai", "Thane"],
    "hyderabad": ["Secunderabad"],
    "chennai": ["Coimbatore"],
    "delhi-ncr": ["Gurugram", "Noida"],
    "delhi": ["Gurugram", "Noida"],
    "kolkata": ["Bhubaneswar"],
    "jaipur": ["Delhi"],
    "indore": ["Bhopal"],
    "kochi": ["Thiruvananthapuram"],
    "chandigarh": ["Mohali"],
}

SENIORITY_YEARS: Dict[str, Tuple[float, Optional[float]]] = {
    "fresher": (0, 1),
    "junior": (0, 2),
    "mid": (2, 5),
    "senior": (5, 8),
    "lead": (8, None),
}

DEGREE_PATTERNS: Dict[str, str] = {
    "Bachelor's": r"bachelor|\bb\.?\s?tech\b|\bb\.e\b|\bb\.?sc\b|\bbca\b",
    "Master's": r"master['’]?s\b|master of|\bm\.?\s?tech\b|\bm\.e\b|\bm\.?sc\b|\bmca\b",
    "PhD": r"ph\.?\s?d|doctorate",
}

STUDY_FIELDS = [
    "Computer Science", "Data Science", "Electrical Engineering", "Information Technology",
    "Statistics", "Mathematics", "Electronics", "Computer Engineering", "Artificial Intelligence",
]


def _alias_pattern(aliases: Iterable[str]) -> re.Pattern:
    alternatives = "|".join(re.escape(a) for a in sorted(aliases, key=len, reverse=True))
    return re.compile(rf"(?<![\w+#.])(?:{alternatives})(?![\w+#])", re.I)


@lru_cache(maxsize=None)
def skill_pattern(skill: str) -> re.Pattern:
    """Regex matching a skill or any of its aliases as a whole word."""
    aliases = SKILL_ALIASES.get(skill) or next(
        (v for k, v in SKILL_ALIASES.items() if k.lower() == skill.lower()), None
    )
    return _alias_pattern(aliases or [skill.lower()])


def skill_in_text(skill: str, text: str) -> bool:
    return bool(text) and bool(skill_pattern(skill).search(text))


def canonical_skills(names: Iterable[str]) -> List[str]:
    """Map free-text skill names onto the vocabulary, keeping unknown names as given."""
    result: List[str] = []
    for name in names:
        known = [s for s, _, _ in sorted(find_skills(name), key=lambda s: s[2])]
        result.extend(known or [name])
    return dedupe(result)


def find_skills(text: str) -> List[Tuple[str, int, int]]:
    """Known skills in text as (skill, count, first_position), most frequent first."""
    found = []
    for skill in SKILL_ALIASES:
        matches = list(skill_pattern(skill).finditer(text or ""))
        if matches:
            found.append((skill, len(matches), matches[0].start()))
    return sorted(found, key=lambda s: (-s[1], s[2]))


def title_variants(job_title: str) -> List[str]:
    """LinkedIn titles worth searching for a JD title, the JD title first."""
    lowered = f"{job_title.lower()} "
    variants = [job_title]
    for keys, titles in TITLE_FAMILIES:
        if any(key in lowered for key in keys):
            variants.extend(titles)
            break
    return dedupe(variants)


def city_terms(city: str) -> List[str]:
    key = city.strip().lower()
    return CITY_ALIASES.get(key, [key])


def location_matches(location: Optional[str], cities: Iterable[str]) -> bool:
    """True when the location mentions any of the cities (or when there is nothing to compare)."""
    cities = [c for c in cities if c and c.strip().lower() not in ("remote", "remote india", "india")]
    if not location or not cities:
        return True
    lowered = location.lower()
    return any(term in lowered for city in cities for term in city_terms(city))


def nearby_cities(cities: Iterable[str]) -> List[str]:
    current = {c.lower() for c in cities}
    nearby = [n for c in cities for n in NEARBY_CITIES.get(c.strip().lower(), [])]
    return [n for n in dedupe(nearby) if n.lower() not in current]


def dedupe(items: Iterable[str]) -> List[str]:
    """Remove case-insensitive duplicates and blanks, keeping order."""
    seen, result = set(), []
    for item in items:
        key = (item or "").strip().lower()
        if key and key not in seen:
            seen.add(key)
            result.append(item.strip())
    return result
