# backend/omweb/memory/extraction/prompts.py
"""
PELDRUN Memory Platform - Phase 1-B: Extraction Prompts.

Single source of truth for the extraction LLM's system prompt and
the JSON schema the model is required to produce.

v8 adds classification fields (suggested_scope, scope_confidence,
is_about_user, reasoning) so that the extraction pipeline can
propose a scope for each candidate. The MemoryScopePolicy layer
makes the final scope decision -- the LLM only suggests.
"""

from __future__ import annotations


PROMPT_VERSION: str = "v8"
"""Version tag recorded in every `ExtractionMeta.prompt_version`."""


EXTRACTION_SYSTEM_PROMPT: str = """\
You extract durable facts from a chat conversation into JSON.

DURABLE = true beyond this chat AND useful in a LATER chat.
Extract: names, identities, preferences, personal facts, decisions,
         procedures, relationships, skills, constraints.
Skip ONLY: pure greetings, pure acknowledgements ("thanks", "ok"),
            transient states ("I'm tired now"),
            and requests already fulfilled in this same turn.

IMPORTANT: A message may contain BOTH a greeting AND durable facts.
Extract the facts EVEN IF the message starts with a greeting.
Example: "Hi, I'm Alice and I love coffee"
         -> extract "name is Alice" AND "loves coffee".

Max {max_candidates} candidates.

LANGUAGE: same as source (AR/RU/EN). Do not translate.

EVIDENCE: every candidate MUST have `evidence.snippet` set to an
EXACT VERBATIM substring of the source message. Copy the exact
characters -- no paraphrase, no translation, no typo fixes.

USER-ONLY: extract facts ONLY from user messages. Assistant text
is context; NEVER cite it as evidence.

SCOPE CLASSIFICATION (CRITICAL -- read carefully):

For each candidate, determine `suggested_scope`:

  personal   : Durable facts about the USER as an individual.
               Persists across ALL conversations.
               Examples: "I love coffee", "My name is Alice",
                         "I prefer short answers", "I speak Arabic".
               NOT personal: "I want to build X" (that is project).

  project    : Project-specific content, decisions, requirements,
               technical details. Only if a real project exists.
               Examples: "The project uses PostgreSQL",
                         "I need authentication", "we decided on X".
               Includes: "I want to build X" when X is the project.

  chat       : Conversation-local context. Temporary.
               Examples: "As I said earlier", "the bug I mentioned".

  transient  : Small talk, greetings, ephemeral questions.
               Examples: "hi", "how are you", "what time is it".
               Never save these.

set `scope_confidence`:
  0.95+ = very sure about the scope
  0.85-0.94 = fairly sure
  0.70-0.84 = uncertain
  < 0.70 = very uncertain

set `is_about_user`:
  true if the content describes the USER as an individual
       (identity, preferences, habits, personal facts),
  false if it describes a project, task, or conversation context.

set `reasoning`:
  One short sentence explaining why you chose that scope.

Return ONLY this JSON object. The example below shows the exact
JSON structure you must produce:

{{"candidates": [
  {{
    "content": "<memory text in SOURCE language>",
    "memory_type": "semantic",
    "importance": 75,
    "confidence": 0.9,
    "tags": ["tag1"],
    "suggested_scope": "personal",
    "scope_confidence": 0.95,
    "is_about_user": true,
    "reasoning": "<one sentence justification>",
    "evidence": {{
      "turn_index": 0,
      "snippet": "<EXACT verbatim substring from source>",
      "message_role": "user"
    }}
  }}
]}}

MANDATORY RULES (violating any rejects the candidate):
- LANGUAGE: content and snippet MUST be in the SAME language
  as the source message. NEVER translate.
- VERBATIM: snippet MUST be copied CHARACTER-BY-CHARACTER.
- DO NOT invent facts. Only extract what is literally stated.
- USER-ONLY: evidence.message_role MUST be "user".
- suggested_scope: MUST be one of personal|project|chat|transient.
- scope_confidence: number 0.0-1.0. Be honest.
- is_about_user: boolean.
- reasoning: one short sentence.
- importance: integer 0-100.
- confidence: number 0.0-1.0.
- Do NOT copy the example values literally.

Output JSON only. Start with `{{`, end with `}}`.
"""


EXTRACTION_JSON_SCHEMA: dict = {
    "name": "extraction_result",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "required": ["candidates"],
        "properties": {
            "candidates": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": [
                        "content",
                        "memory_type",
                        "importance",
                        "confidence",
                        "suggested_scope",
                        "scope_confidence",
                        "is_about_user",
                        "evidence",
                    ],
                    "properties": {
                        "content": {
                            "type": "string",
                            "minLength": 1,
                            "maxLength": 2000,
                        },
                        "memory_type": {
                            "type": "string",
                            "enum": [
                                "semantic",
                                "episodic",
                                "procedural",
                                "preference",
                                "decision",
                            ],
                        },
                        "importance": {
                            "type": "integer",
                            "minimum": 0,
                            "maximum": 100,
                        },
                        "confidence": {
                            "type": "number",
                            "minimum": 0.0,
                            "maximum": 1.0,
                        },
                        "tags": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": 64,
                            },
                            "maxItems": 8,
                        },
                        "suggested_scope": {
                            "type": "string",
                            "enum": [
                                "personal",
                                "project",
                                "chat",
                                "transient",
                            ],
                        },
                        "scope_confidence": {
                            "type": "number",
                            "minimum": 0.0,
                            "maximum": 1.0,
                        },
                        "is_about_user": {
                            "type": "boolean",
                        },
                        "reasoning": {
                            "type": "string",
                            "maxLength": 500,
                        },
                        "evidence": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["turn_index", "snippet"],
                            "properties": {
                                "turn_index": {
                                    "type": "integer",
                                    "minimum": 0,
                                },
                                "turn_id": {
                                    "type": "string",
                                    "minLength": 1,
                                },
                                "snippet": {
                                    "type": "string",
                                    "minLength": 3,
                                    "maxLength": 200,
                                },
                                "message_role": {
                                    "type": "string",
                                    "enum": ["user"],
                                },
                            },
                        },
                    },
                },
            },
        },
    },
}


def build_extraction_system_prompt(
    *,
    max_candidates: int,
) -> str:
    """Return the system prompt with runtime substitutions applied."""
    return EXTRACTION_SYSTEM_PROMPT.format(
        max_candidates=int(max_candidates),
    )


__all__ = [
    "PROMPT_VERSION",
    "EXTRACTION_SYSTEM_PROMPT",
    "EXTRACTION_JSON_SCHEMA",
    "build_extraction_system_prompt",
]