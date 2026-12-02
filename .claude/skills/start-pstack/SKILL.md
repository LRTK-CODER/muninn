---
name: start-pstack
description: pstack의 poteto-mode를 Claude가 직접 연다. muninn에서 저장소를 바꾸는 모든 일(기능, 버그 수정, 조사, 리팩터링, 측정, 자동 진행, 오타와 한두 줄 수정, 단순 설정 변경)을 시작할 때, 계획이나 수정보다 먼저 세션마다 한 번 부른다. 질문에 답하는 일에는 부르지 않는다.
---

# pstack 열기

이 세션에서 poteto-mode를 연다. 사용자가 `/pstack:poteto-mode`를 입력한 것과 같다.

1. `~/.claude/plugins/installed_plugins.json`을 읽는다. `pstack@cursor-plugins` 항목의 `installPath`가 `<pstack>`이다. 항목이 여럿이면 `projectPath`가 이 저장소의 주 작업 폴더인 것을 쓰고, 없으면 `scope`가 `user`인 것을 쓴다.
2. `<pstack>/docs/harness/claude-code.md`를 읽는다.
3. `<pstack>/skills/poteto-mode/SKILL.md`를 끝까지 읽고 따른다.
4. 일에 맞는 playbook을 고르고 바로 연다: `uv run python -m devgates.pstack open <playbook> --task "<사용자의 목표>"`. `<playbook>`은 `<pstack>/skills/poteto-mode/playbooks/`의 파일 이름이다(`feature`, `bug-fix`, `investigation`, `refactoring` 등). 명령이 번호 붙은 단계를 찍고 이 세션의 기록(`.audit/gates/pstack/<세션>.json`)에 남긴다. 일이 진행되는 대로 단계마다 `done <n> --note "<근거>"`나 `skip <n> --reason "<이유>"`로 표시한다. 머지가 끝난 뒤에야 하는 단계(전달이나 멈춤 등)는 `later <n> --reason "<왜 머지 뒤인가>"`로 표시하고, 하고 나서 `done`으로 바꾼다. `status`가 지금 표시를 보여 준다. 일이 바뀌면 다시 `open`한다(이전 기록은 `history`에 남는다).

이 기록이 없으면 hook이 `git commit`, `git push`, `devgates.post`, `devgates.merge`, `devgates.round freeze|start|post`, 저장소 파일의 Write와 Edit(`.audit/`와 `docs/handoff/` 제외)를 막고, 표시 없는 단계가 있으면 `devgates.merge`가 막는다(`later`는 표시로 친다)(결정 0079).

항목이나 파일이 없으면 멈추고 사용자에게 알린다. 기억하는 절차로 대신하지 않는다.

pstack과 `.claude/rules/`가 다르면 `.claude/rules/`를 따른다.
