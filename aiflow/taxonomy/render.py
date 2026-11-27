"""Render the taxonomy into the prompt block sent to the analyze model."""


def render_taxonomy(taxonomy):
    lines = ["ALLOWED MAIN TOPICS (use the id exactly):"]
    for topic in taxonomy.topics:
        line = f"- {topic.id} [{topic.grouping}] {topic.label}: {topic.definition}"
        if topic.guidance:
            line += f" Distinguish: {topic.guidance}"
        lines.append(line)

    lines.append("")
    lines.append("ALLOWED SUBTOPICS (only valid under their parent topic):")
    if taxonomy.subtopics:
        for subtopic in taxonomy.subtopics:
            line = (
                f"- {subtopic.id} (parent: {subtopic.parent_id}) {subtopic.label}: "
                f"{subtopic.definition}"
            )
            if subtopic.guidance:
                line += f" Distinguish: {subtopic.guidance}"
            lines.append(line)
    else:
        lines.append("- none")

    lines.append("")
    lines.append(
        "LIMITS: return every main topic that fits and every subtopic that fits. "
        "Mark exactly one topic primary. Confidence is between 0 and 1."
    )
    return "\n".join(lines)
