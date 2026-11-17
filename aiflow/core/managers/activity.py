from ..database.activity import get_and_shift_activity

class ActivityService:
    def shift_activity_for_user(self, user_id: int):
        result = get_and_shift_activity(user_id)
        if result:
            name, description = result
            return f"First activity: {name} - {description}"
        
        return "No activities found."