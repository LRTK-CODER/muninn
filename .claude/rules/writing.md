# 글쓰기 규칙 (muninn)

## 목적

다른 사람이 읽을 글을 쓸 때의 규칙을 정한다.

## 적용 대상

다른 사람이 읽는 모든 글에 적용한다: 설계 문서, 결정 파일(`docs/decisions/`), Issue, Issue 코멘트, PR 제목과 본문, 커밋 메시지, README.

## 규칙

- 이런 글을 쓰거나 다듬을 때는 **`/lrtk-writing:clay-ai-write` 스킬을 먼저 불러서 따른다.**
- 글의 **내용**은 clay-ai-write가 정한다.
  - 사용자가 말한 사실과 결론만 쓴다.
  - 사용자가 정하지 않은 결정, 제안, 평가가 필요하면 쓰기 전에 묻는다. 자동 진행(`pstack-workflow.md`)에서는 묻지 않고 Claude가 정하고, 글에 누가 정했는지 적는다.
  - Claude의 생각은 본문에 넣지 않고 "Claude 제안"으로 따로 표시한다.
  - 사용자가 위임한 범위 안에서 Claude가 정한 결정은 묻지 않고 쓴다. 글에 누가 정했는지 적는다(예: 결정 파일의 `Decided by`).
- 글의 **형식**은 pstack이 정한 것을 그대로 따른다.
  - PR 본문의 항목 순서(Why, What changed 등)
  - Conventional Commits 제목
  - `/technical-writing`, `/unslop`
- 둘이 부딪히면 clay-ai-write가 우선한다. 예를 들어 pstack 형식의 항목을 채울 내용이 사용자 입력에 없으면, 그 항목을 지어내지 않고 비우거나 사용자에게 묻는다.
- 언어 규칙은 `git-workflow.md`를 따른다. 커밋, PR, Issue, 주석은 영어로 쓴다.
