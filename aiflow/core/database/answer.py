from django.utils.timezone import now
from django.core.exceptions import ObjectDoesNotExist
from aiflow.models import Question, Answer, User, UserSession

def save_answer(user_id: int, session_id: str, question_id: int, answer_text: str,  scores_json: dict):
    from aiflow.core.database import create_log

    try:
        question = Question.objects.get(question_id=question_id)
        user = User.objects.get(id=user_id)
        session = UserSession.objects.get(session_key=session_id)

        Answer.objects.update_or_create(
            question=question,
            session=session,
            user=user,
            defaults={
                "answer_text": answer_text,
                "answer_key": "",
                "scores": scores_json if answer_text != "skip" else {},
                "created_at": now(),
                "answerd": True
            }
        )
        return question
    
    except ObjectDoesNotExist as e:
        create_log(session_id, "save_answer error", {"error": str(e)})
        return None