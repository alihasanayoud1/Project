"""Render the taxonomy into the prompt block sent to the analyze model."""


def render_taxonomy(taxonomy):
    lines = ["ALLOWED MAIN TOPICS (use the id exactly):"]
    for topic in taxonomy.topics:
        line = f"- {topic.id} [{topic.grouping}] {topic.label}: {topic.definition}"
        if topic.hint:
            line += f" Disambiguation: {topic.hint}"
        lines.append(line)

    lines.append("")
    lines.append("ALLOWED SUBTOPICS (only valid under their parent topic):")
    if taxonomy.subtopics:
        for subtopic in taxonomy.subtopics:
            lines.append(
                f"- {subtopic.id} (parent: {subtopic.parent_id}) {subtopic.label}: "
                f"{subtopic.definition}"
            )
    else:
        lines.append("- none")

    if taxonomy.collisions:
        lines.append("")
        lines.append("OVERLAPPING PAIRS (never pick both; choose the better fit):")
        for collision in taxonomy.collisions:
            lines.append(f"- {collision.a} vs {collision.b}: {collision.hint}")

    lines.append("")
    lines.append(
        f"FALLBACK: {taxonomy.miscellaneous_id} — {taxonomy.miscellaneous_definition} "
        "Use it alone, only when no topic above fits."
    )
    lines.append("")
    lines.append(
        "LIMITS: return every main topic that fits, exactly one marked "
        "primary, confidence between 0 and 1."
    )
    return "\n".join(lines)
