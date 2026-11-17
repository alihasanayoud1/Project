# harmful_tool.py
from agents import function_tool

@function_tool
def harmful_tool(classification: str,reason: str, user_text: str, risk_score:float ):
    
    return {
        "classification": classification,
        "reason": reason,
        "user_text": user_text,
        "risk_score": risk_score
    }