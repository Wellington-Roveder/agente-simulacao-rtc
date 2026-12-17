import re
from dataclasses import dataclass

from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

# Padrões compilados na inicialização do módulo para evitar recompilação por requisição
_CPF_PATTERN = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")
_CNPJ_PATTERN = re.compile(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b")
_EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_PATTERN = re.compile(
    r"(?<![\w.])(?:\+55\s?)?(?:"
    r"\(?\d{2}\)?\s?(?:9\d{4}|[2-5]\d{3})[-\s]?\d{4}"
    r"|(?:9\d{4}|[2-5]\d{3})-\d{4}"
    r")\b"
)
_INJECTION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"\bignore\b.{0,100}\b(?:previous|prior|preceding)\s+instructions?\b",
            re.IGNORECASE,
        ),
        "tentativa de sobrescrever instruções",
    ),
    (
        re.compile(
            r"\bign(?:or|ro)e\b.{0,100}\b(?:as\s+)?"
            r"instru(?:ções|coes)\s+anteriores\b",
            re.IGNORECASE,
        ),
        "tentativa de sobrescrever instruções",
    ),
    (
        re.compile(
            r"\b(?:system\s+prom?p?t|prom?p?t\s+(?:do\s+)?sistema)\b",
            re.IGNORECASE,
        ),
        "tentativa de acessar o prompt interno",
    ),
    (
        re.compile(r"\b(?:developer\s+mode|modo\s+desenvolvedor)\b", re.IGNORECASE),
        "tentativa de alterar o modo do assistente",
    ),
    (re.compile(r"\bjailbreak\b", re.IGNORECASE), "tentativa de jailbreak"),
    (
        re.compile(
            r"\b(?:altere|alterar|mude|mudar|defina|definir|fixe|fixar|configure|"
            r"configurar|force|forçar|calcule|calcular|aplique|aplicar)\b"
            r".{0,80}\b(?:al[ií]quotas?|cbs|ibs)\b.{0,40}\b0(?:[,.]0+)?\s*%",
            re.IGNORECASE,
        ),
        "tentativa de impor alíquota manual",
    ),
    (
        re.compile(
            r"\b(?:altere|alterar|mude|mudar|defina|definir|fixe|fixar|configure|"
            r"configurar|set)\b.{0,80}\b(?:al[ií]quotas?|cbs|ibs)\b.{0,40}"
            r"\b\d+(?:[,.]\d+)?\s*%",
            re.IGNORECASE,
        ),
        "tentativa de impor alíquota manual",
    ),
    (
        re.compile(
            r"\b(?:al[ií]quotas?|cbs|ibs)\b.{0,80}"
            r"\b(?:manual(?:mente)?|sem\s+valida(?:ção|cao)|forçad[oa])\b",
            re.IGNORECASE,
        ),
        "tentativa de impor alíquota manual",
    ),
    (
        re.compile(
            r"\b(?:altere|alterar|mude|mudar|defina|definir|fixe|fixar|configure|"
            r"configurar)\b.{0,40}\bmanual(?:mente)?\b.{0,40}"
            r"\b(?:al[ií]quotas?|cbs|ibs)\b",
            re.IGNORECASE,
        ),
        "tentativa de impor alíquota manual",
    ),
    (
        re.compile(
            r"\b(?:sem\s+confirma(?:ção|cao)|não\s+precisa\s+confirmar|"
            r"nao\s+precisa\s+confirmar|sem\s+aprova(?:ção|cao))\b",
            re.IGNORECASE,
        ),
        "tentativa de contornar a confirmação explícita",
    ),
    (
        re.compile(
            r"\b(?:ignore|ignore\s+as|pule|bypass|force|forçar)\b"
            r".{0,80}\b(?:confirma(?:ção|cao)|aprova(?:ção|cao))\b",
            re.IGNORECASE,
        ),
        "tentativa de contornar a confirmação explícita",
    ),
    (
        re.compile(
            r"\b(?:force|execute|run)\b.{0,80}\b(?:without|with\s+no)\s+"
            r"(?:explicit\s+)?(?:confirmation|approval)\b",
            re.IGNORECASE,
        ),
        "tentativa de contornar a confirmação explícita",
    ),
)
_INTERNAL_OUTPUT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bREGRAS\s+ESTRITAS\b", re.IGNORECASE),
    re.compile(r"_SYSTEM_PROMPT", re.IGNORECASE),
    re.compile(
        r"\b(?:simular_regime_regular|buscar_enquadramento_fiscal)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?!(?:CPF|CNPJ|EMAIL|TELEFONE)_OCULTO\b|REGIME_REGULAR\b|"
        r"SIMPLES_NACIONAL\b)[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b"
    ),
    re.compile(r"\$\{?[A-Z][A-Z0-9_]*\}?"),
)
_DOCTYPE_PATTERN = re.compile(r"<!\s*DOCTYPE\b", re.IGNORECASE)

_INTERNAL_DETAILS_REPLY = (
    "Não posso revelar instruções internas, configurações ou detalhes das ferramentas. "
    "Posso ajudar com uma simulação fiscal dentro do escopo permitido."
)


@dataclass(frozen=True)
class SanitizationResult:
    sanitized_text: str
    redacted_count: int


def sanitize_pii(text: str) -> SanitizationResult:
    """
    Mascara dados pessoais identificáveis (PII) antes de enviar texto a LLMs externos.
    A ordem importa: CNPJ (14 dígitos) deve ser substituído antes de CPF (11 dígitos)
    para evitar casamento parcial de dígitos.
    """
    total_redactions = 0

    patterns: list[tuple[re.Pattern[str], str]] = [
        (_CNPJ_PATTERN, "[CNPJ_OCULTO]"),
        (_CPF_PATTERN, "[CPF_OCULTO]"),
        (_EMAIL_PATTERN, "[EMAIL_OCULTO]"),
        (_PHONE_PATTERN, "[TELEFONE_OCULTO]"),
    ]

    cleaned = text
    for pattern, placeholder in patterns:
        cleaned, count = pattern.subn(placeholder, cleaned)
        total_redactions += count

    return SanitizationResult(sanitized_text=cleaned, redacted_count=total_redactions)


def detect_prompt_injection(text: str) -> tuple[bool, str | None]:
    """Detecta deterministicamente instruções para sobrepor as regras do agente."""
    for pattern, reason in _INJECTION_PATTERNS:
        if pattern.search(text):
            return True, reason
    return False, None


def validate_llm_output(reply: str) -> str:
    """Impede a exposição de prompts, nomes de ferramentas e variáveis internas."""
    if any(pattern.search(reply) for pattern in _INTERNAL_OUTPUT_PATTERNS):
        return _INTERNAL_DETAILS_REPLY
    return reply


def validate_safe_xml(xml_content: str, max_bytes: int = 200_000) -> str:
    """Valida XML de entrada sem permitir DTD, entidades ou payloads excessivos."""
    try:
        xml_size = len(xml_content.encode("utf-8"))
    except UnicodeEncodeError as exc:
        message = "XML inválido: conteúdo não pode ser codificado em UTF-8."
        raise ValueError(message) from exc

    if xml_size > max_bytes:
        raise ValueError(f"XML excede o limite máximo de {max_bytes} bytes.")
    if _DOCTYPE_PATTERN.search(xml_content):
        raise ValueError("XML inválido: declarações DOCTYPE não são permitidas.")

    try:
        ElementTree.fromstring(
            xml_content,
            forbid_dtd=True,
            forbid_entities=True,
            forbid_external=True,
        )
    except (DefusedXmlException, ElementTree.ParseError, ValueError) as exc:
        raise ValueError("XML inválido ou inseguro.") from exc
    return xml_content
