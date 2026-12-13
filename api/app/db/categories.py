"""Подкатегории: товар из «Оптика / Микроскопы» находится и по «Оптике»."""
from sqlalchemy import Select, select

from .models import Category


def with_subcategories(condition) -> Select:
    """id категорий, подходящих под condition, и всех их подкатегорий на любую глубину.

    UNION, а не UNION ALL: если в данных случится цикл родителей, запрос всё равно закончится."""
    tree = select(Category.id).where(condition).cte("category_tree", recursive=True)
    tree = tree.union(select(Category.id).where(Category.parent_id == tree.c.id))
    return select(tree.c.id)


def tree_order(categories: list[Category]) -> list[Category]:
    """Верхние категории по порядку и названию, под каждой — её подкатегории."""
    children: dict[int | None, list[Category]] = {}
    for category in categories:
        children.setdefault(category.parent_id, []).append(category)
    known = {category.id for category in categories}
    ordered, seen = [], set()

    def walk(parent_id):
        for category in sorted(children.get(parent_id, []), key=lambda c: (c.sort_order, c.name)):
            if category.id not in seen:
                seen.add(category.id)
                ordered.append(category)
                walk(category.id)

    walk(None)
    # Родитель не найден (или цикл) — такие категории не теряются, идут в конце
    for parent_id in children:
        if parent_id is not None and parent_id not in known:
            walk(parent_id)
    ordered += sorted((c for c in categories if c.id not in seen), key=lambda c: (c.sort_order, c.name))
    return ordered
