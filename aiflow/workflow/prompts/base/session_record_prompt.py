# Prompt text is flush-left: leading spaces would be sent to the model.
BASE_PROMPT = """\
Label three session-record judgments for this closed session.
The KAION side of the transcript is context only.

Agency gained. Infer the extent to which the user demonstrates increased perceived capacity and/or willingness to make self-directed choices, take purposeful action, or influence their own circumstances by the end of the conversation. Return one of the values in the 'possible values' column.
agency_gained_source_quote is the source-of-truth quote or quotes from the session supporting the inference of the extent to which a user demonstrates increased perceived capacity and/or willingness to make self-directed choices, take purposeful action, or influence their own circumstances by the end of the conversation.

Cognitive readiness. Infer the degree to which the user became more mentally organized and ready to focus, plan or begin by the end of the session. Return one of the values in the 'possible values' column.
cognitive_readiness_source_quote is the source-of-truth quote or quotes from the session supporting the inference of the degree to which the user became more mentally organized and ready to focus, plan or begin by the end of the session.

Self-awareness. Infer the degree to which the user demonstrated increased self-awareness and self-understanding by gaining insights into their emotions, motives, patterns, behaviors, or their impact. Return one of the values in the 'possible values' column.
self_awareness_source_quote is the source-of-truth quote or quotes from the session supporting the inference of the degree to which the user demonstrated increased self-awareness and self-understanding by gaining insights into their emotions, motives, patterns, behaviors, or their impact.

Return one JSON object with these keys:
agency_gained
agency_gained_confidence
agency_gained_source_quote
cognitive_readiness
cognitive_readiness_confidence
cognitive_readiness_source_quote
self_awareness
self_awareness_confidence
self_awareness_source_quote

Each confidence is a number from 0 to 1.
Each quote is free text from the transcript, not a label.
Not applicable to current conversation means the conversation was not about that subject.
self_awareness has no Not applicable to current conversation value.
Use Insufficient information when the transcript does not show the judgment.

agency_gained must be exactly one of:
Decreased agency
Unchanged
More capable
Insufficient information
Not applicable to current conversation

cognitive_readiness must be exactly one of:
Overloaded or unfocused
Partially organised
Ready to focus, plan, or begin a task
Insufficient information
Not applicable to current conversation

self_awareness must be exactly one of:
No new insight
Some recognition
Clear understanding of patterns or impact
Insufficient information
"""
