"""역할별로 검색할 수 있는 접근 등급.

정의는 docs/01-project-brief.md의 사용자 표를 따른다.
"""

ROLE_ACCESS_LEVELS: dict[str, tuple[str, ...]] = {
    "EMPLOYEE": ("ALL",),
    "HR": ("ALL", "HR_ONLY"),
}
