# 결정 기록 규칙 (muninn)

## 목적

결정은 조사하고 근거를 갖고 내린다. 조사 과정과 최종 결정을 어디에 남길지 정한다.

## 조사와 근거: GitHub Issue

- 결정이 필요한 일은 `research` 라벨을 붙인 Issue로 연다.
- 조사 과정, 근거, 비교한 선택지는 그 Issue의 코멘트에 남긴다. 영어로 쓴다.
- 결정이 나면 Issue를 닫기 전에 결정 파일을 만든다.

## 최종 결정: `docs/decisions/`

- 파일 이름: `NNNN-short-title.md`. 번호는 0001부터 순서대로 붙인다. 예: `0001-use-langgraph.md`.
- 영어로, 짧게 쓴다. 형식:

```markdown
# 0001. Use LangGraph for flows and agent nodes

- Status: accepted
- Date: 2026-11-14
- Issue: #12

## Decision
One or two sentences.

## Why
One to three bullets.
```

- `Status`는 `accepted`, `superseded by NNNN` 둘 중 하나다. 결정을 바꿀 때는 기존 파일을 고치지 않고 새 파일을 만든다. 기존 파일의 `Status`만 `superseded by NNNN`으로 바꾼다.
- 코드를 짜기 전에 관련 결정이 있는지 `docs/decisions/`를 먼저 확인한다.

## 설계 문서와의 관계

- `docs/superpowers/specs/2026-11-14-muninn-design.md`는 초안이다. 초안의 항목은 이 절차를 거쳐 결정 파일이 생기면 확정된 것으로 본다.
