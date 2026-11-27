# Prompt text is flush-left: leading spaces would be sent to the model.
EMOTIONAL_CHANGE_PROMPT = """\
Label the shift in the user's emotional state from the start of this closed session to the end.
The assistant side of the transcript is context only.

Infer whether the user's emotional state changes between the beginning to the end of the session, and characterize the nature of that change. Return one of the values in the allowed list.

Return one JSON object with these keys:
emotional_change
emotional_change_confidence
emotional_change_source_quote

emotional_change must be exactly one of:
More distressed
Unchanged
Better regulated
Insufficient information

emotional_change is whether the emotional state moved between the start of the session and the end: more distressed, unchanged, or better regulated. It is not a second copy of the ending mood.
emotional_change_confidence is a number from 0 to 1.
emotional_change_source_quote is the source-of-truth quote or quotes from the session supporting the inference of whether the user's emotional state changes between the beginning to the end of the session, and the nature of that change.
There is no Not applicable value.
Use Insufficient information when the transcript does not show the change.
"""

# Prompt text is flush-left: leading spaces would be sent to the model.
# The interpersonal evidence line on the sheet says to return a choice.
# That field is a quote, so the choice sentence is omitted.
FOLLOW_UP_PROMPT = """\
Label four follow-up judgments for this closed session.
The assistant side of the transcript is context only.

Decision and action readiness. Infer the extent to which the session helped the user establish a sense of direction, reach a decision, or identify a realistic and actionable next step. Return one of the values in the column 'possible values'.
decision_action_readiness_source_quote is the source-of-truth quote or quotes from the session supporting the inference of the extent to which the session helped the user establish a sense of direction, reach a decision, or identify a realistic and actionable next step.

Coping readiness. Infer whether the user identified a suitable coping strategy and whether they feel prepared/confident to use the strategy. Return one of the values in the 'possible values' column.
coping_readiness_source_quote is the source-of-truth quote or quotes from the session supporting the inference of whether the user identified a suitable coping strategy and whether they feel prepared/confident to use the strategy.

Interpersonal readiness. Infer the degree to which the user demonstrates improved readiness and ability to provide a constructive interpersonal response by the end of the session. Return one of the values in the 'possible values' column.
interpersonal_readiness_source_quote is the source-of-truth quote or quotes from the session supporting the inference of the degree to which the user demonstrates improved readiness and ability to provide a constructive interpersonal response by the end of the session.

Readiness and willingness to change. Infer the extent to which the user expresses resistance to, openness towards, or motivation for change during the session. Return one of the values in the 'possible values' column.
readiness_willingness_change_source_quote is the source-of-truth quote or quotes from the session supporting the inference of the extent to which the user expresses resistance to, openness towards, or motivation for change during the session.

Return one JSON object with these keys:
decision_action_readiness
decision_action_readiness_confidence
decision_action_readiness_source_quote
coping_readiness
coping_readiness_confidence
coping_readiness_source_quote
interpersonal_readiness
interpersonal_readiness_confidence
interpersonal_readiness_source_quote
readiness_willingness_change
readiness_willingness_change_confidence
readiness_willingness_change_source_quote

Each confidence is a number from 0 to 1.
Each quote is free text from the transcript, not a label.
Not applicable to current conversation means the conversation was not about that subject.
Use Insufficient information when the transcript does not show the judgment.

decision_action_readiness must be exactly one of:
No direction or decision
Options or general direction identified
Clear decision and realistic next step
Insufficient information
Not applicable to current conversation

coping_readiness must be exactly one of:
No suitable coping response
Strategy identified
Prepared and confident to use the strategy
Insufficient information
Not applicable to current conversation

interpersonal_readiness must be exactly one of:
Still reactive or unprepared
Some preparation
Ready for a constructive conversation
Insufficient information
Not applicable to current conversation

readiness_willingness_change must be exactly one of:
Resistant or unwilling
Considering change
Willing and motivated to change
Insufficient information
Not applicable to current conversation
"""
