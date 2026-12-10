#Actionableitems , decision , questions 

from langchain_groq import ChatGroq
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser
from langchain_text_splitters import RecursiveCharacterTextSplitter
from langchain_core.runnables import RunnablePassthrough, RunnableLambda
from groq import RateLimitError
import os
import re
import time


def get_llm():
    return ChatGroq(model="openai/gpt-oss-120b", groq_api_key=os.getenv("GROQ_API_KEY"), temperature=0.2)


def split_transcript(transcript: str) -> list[str]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=3000,
        chunk_overlap=200,
    )
    return splitter.split_text(transcript)


def _get_retry_delay(exc: RateLimitError, attempt: int) -> float:
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None) if response else None
    if headers:
        retry_after_ms = headers.get("retry-after-ms")
        if retry_after_ms:
            try:
                return max(float(retry_after_ms) / 1000.0 + 1.0, 1.0)
            except ValueError:
                pass
        retry_after = headers.get("retry-after")
        if retry_after:
            try:
                return max(float(retry_after) + 1.0, 1.0)
            except ValueError:
                pass

    match = re.search(
        r"try again in\s+(?:(\d+)m)?([0-9]+(?:\.[0-9]+)?)\s*(ms|s)",
        str(exc),
        re.IGNORECASE,
    )
    if match:
        minutes = float(match.group(1) or 0)
        value = float(match.group(2))
        unit = match.group(3).lower()
        seconds = minutes * 60.0 + (value / 1000.0 if unit == "ms" else value)
        return max(seconds + 1.0, 1.0)

    # TPM limits reset over a 60s window; back off up to 65s when reset timing is absent.
    return min(65.0, 15.0 * (2 ** attempt))


def _invoke_with_retry(chain, text: str, max_attempts: int = 5) -> str:
    for attempt in range(max_attempts):
        try:
            return chain.invoke(text)
        except RateLimitError as exc:
            if attempt == max_attempts - 1:
                raise
            time.sleep(_get_retry_delay(exc, attempt))


def build_chain(system_prompt : str):
    llm = get_llm()
    return (
        RunnablePassthrough() | RunnableLambda(lambda x : {"text" : x}) |ChatPromptTemplate.from_messages([
        ("system", system_prompt),
        ("human","{text}"),
    ]) | llm |StrOutputParser()
    )


def _extract_in_chunks(system_prompt: str, combine_prompt: str, empty_message: str, transcript: str) -> str:
    chain = build_chain(system_prompt)
    chunks = split_transcript(transcript)

    if len(chunks) <= 1:
        return _invoke_with_retry(chain, transcript)

    chunk_results = [_invoke_with_retry(chain, chunk) for chunk in chunks]
    normalized_empty = empty_message.rstrip(".").lower()
    empty_variation_re = re.compile(
        r"^(?:\d+\.\s*)?(?:there\s+(?:are|were)\s+)?no\s+"
        r"(?:(?:new|clear|explicit|specific|additional|further|relevant|key|open|unresolved)\s+)*"
        r"(?:action\s+items?|decisions?|questions?)"
        r"(?:\s+or\s+topics?(?:\s+needing\s+follow-?up)?)?"
        r"(?:\s+(?:were|are))?"
        r"(?:\s+(?:found|mentioned|identified|made|present|discussed|raised|noted|specified))?"
        r"(?:\s+in\s+(?:this|the)\s+[\w\s,-]+)?$",
        re.IGNORECASE,
    )
    non_empty_results = []
    for res in chunk_results:
        if not res:
            continue
        stripped = res.strip()
        cleaned = re.sub(r"^[\s\*_`\"'-]+|[\s\*_`\"'.!:]+$", "", stripped).lower()
        if (
            not cleaned
            or cleaned in {normalized_empty, "none", "none found", "nothing found", "n/a", "na"}
            or empty_variation_re.fullmatch(cleaned)
        ):
            continue
        non_empty_results.append(stripped)

    if not non_empty_results:
        return empty_message
    if len(non_empty_results) == 1:
        return non_empty_results[0]

    combine_chain = build_chain(combine_prompt)
    return _invoke_with_retry(combine_chain, "\n\n".join(non_empty_results))


def extract_action_items(transcript:str)->str:
    system_prompt = (
         "You are an expert meeting analyst. From the meeting transcript, "
        "extract all action items. For each provide:\n"
        "- Task description\n"
        "- Owner (who is responsible)\n"
        "- Deadline (if mentioned, else write 'Not specified')\n\n"
        "Format as a numbered list. If none found say 'No action items found.'"
    )
    combine_prompt = (
        "You are an expert meeting analyst. Combine and deduplicate these extracted action items "
        "into one numbered list. For each provide:\n"
        "- Task description\n"
        "- Owner (who is responsible)\n"
        "- Deadline (if mentioned, else write 'Not specified')\n\n"
        "Format as a numbered list. If none found say 'No action items found.'"
    )
    return _extract_in_chunks(system_prompt, combine_prompt, "No action items found.", transcript)


def extract_key_decisions(transcript: str) -> str:
    system_prompt = (
        "You are an expert meeting analyst. From the meeting transcript, "
        "extract all key decisions made. Format as a numbered list. "
        "If none found say 'No key decisions found.'"
    )
    combine_prompt = (
        "You are an expert meeting analyst. Combine and deduplicate these extracted key decisions "
        "into one numbered list. If none found say 'No key decisions found.'"
    )
    return _extract_in_chunks(system_prompt, combine_prompt, "No key decisions found.", transcript)


def extract_questions(transcript: str) -> str:
    system_prompt = (
        "From the meeting transcript, extract all unresolved questions "
        "or topics needing follow-up. Format as a numbered list. "
        "If none found say 'No open questions found.'"
    )
    combine_prompt = (
        "Combine and deduplicate these extracted unresolved questions or follow-up topics "
        "into one numbered list. If none found say 'No open questions found.'"
    )
    return _extract_in_chunks(system_prompt, combine_prompt, "No open questions found.", transcript)