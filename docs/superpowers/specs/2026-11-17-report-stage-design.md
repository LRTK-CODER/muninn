# 보고서 단계 설계 (#79)

- 날짜: 2026-11-17
- 상태: **승인됨**(2026-11-17, 결정 0026).
- 표기: **[결정]**은 사용자가 정한 것, **[Claude 제안]**은 Claude가 제안했고 사용자가 아직 확인하지 않은 것. 4절 아래에서 표시가 없는 항목은 **[Claude 제안]**이다.
- 관련: 결정 0024(1단계는 보고서 단계 하나), `2026-11-17-development-process-design.md`, `2026-11-14-muninn-cli-design.md`

## 1. 무엇을, 왜

- 스캔 결과를 받은 사람이 두 가지를 할 수 있게 한다. 개발자가 보고 고친다. 버그바운티에 제출한다. **[결정]**
- 결과는 SARIF로 낸다. 나중에 원하는 양식으로 바꾸기 쉽기 때문이다. **[결정]**
- 동적으로 검증하지 않았다는 표시는 넣지 않는다. **[결정]**
- 지금 상태: `scan` Flow의 마지막 `report` 노드는 40줄 이하의 요약 글만 쓴다. 발견 하나에는 제목, 종류, CWE, 위치(파일과 줄), 엔드포인트, 이유, 근거 줄이 있다. 심각도, 영향, 재현 방법, 고치는 법은 없다. `muninn run export`는 CLI 설계에 있지만 만들지 않았다.

## 2. 목표, 하지 않을 것, 실패의 기준

**목표**
- 발견마다 영향, 재현 방법, 고치는 법이 있다. **[Claude 제안]** 사용자가 이 항목들이 든 시안을 보고 고치지 않았다.
- 발견마다 CVSS 3.1 점수와 CVSS 4.0 점수가 있고, 둘 다 보여 준다. **[결정]**
- `muninn run export <run> --format sarif`가 SARIF 2.1.0 파일을 낸다.

**하지 않을 것 (최소 버전)**
- Markdown이나 플랫폼별 양식으로 바꾸기. 나중에 SARIF에서 변환한다. **[결정]**
- `--format json`, GitHub 코드 스캔용 필드(`security-severity`).
- CVSS의 위협 지표와 환경 지표. 기본 지표만 쓴다.
- SARIF의 `fixes`(기계가 적용할 수 있는 패치). 고치는 법은 글로 쓴다.
- 발견이 있으면 실패로 끝내기. #81의 일이다.
- 정오탐 판별. 이 단계는 발견을 더하거나 빼거나 고치지 않는다.

**실패의 기준**
- 보고서 단계 때문에 `vulnerabilities` 노드의 결과나 벤치마크 점수가 달라진다.
- 고치는 법이 그 코드를 읽지 않고 쓴 일반론이다.

## 3. 방식 (Approaches)

| 방식 | 내용 | 판단 |
|---|---|---|
| **A. 세부를 쓰는 노드 + 내보내기 명령 (선택)** | `scan` Flow의 마지막 `report` 노드가 발견마다 세부를 쓴다. `run export`가 발견과 세부를 합쳐 SARIF를 만든다 | **[결정]** |
| B. 취약점 찾기 노드가 세부까지 쓴다 | 노드가 하나 줄어든다 | 벤치마크가 채점하는 노드를 건드려서 점수가 움직일 수 있다 |
| C. 세부 없이 지금 발견만 SARIF로 낸다 | 가장 작다 | 고치는 법이 없어서 두 용도에 모자란다. A의 첫 Issue가 이 작업이다 |

## 4. 설계

### 4.1 Flow

- `scan` Flow의 마지막 노드 `report`를 바꾼다. 노드 id는 `report` 그대로 두고, 출력은 새 결과 `finding-reports/1`이다. 프롬프트는 새로 쓴다. 지금의 40줄 요약은 없어진다. 사용자가 A를 고를 때 이 점을 들었다.
- `auth` Flow의 `report` 노드와 `report/1` 결과는 그대로 둔다.
- 노드는 앞 노드의 결과(`endpoints`, `auth`, `vulnerabilities`)를 받고, 코드를 읽는 도구(`list_files`, `read_file`, `grep`)를 쓴다. 고치는 법과 재현 방법을 그 코드에 맞게 쓰기 위해서다.
- 노드는 발견을 더하거나 빼거나 고치지 않는다.
- `report` 노드가 실패하면 지금 규칙대로 실행이 실패로 끝난다. `muninn run resume`은 앞 노드의 결과를 그대로 두고 `report` 노드만 다시 돌린다. 엔진은 고치지 않는다.
- 노드 하나는 모델을 40번까지만 부른다. 발견이 아주 많으면 `report` 노드가 이 한도에 걸릴 수 있다. 최소 버전은 이 한도를 그대로 둔다.

### 4.1.1 벤치마크용 Flow

- `endpoints`, `auth`, `vulnerabilities` 세 노드만 있는 Flow `detect`를 새로 둔다. `muninn bench scan`의 기본 Flow를 `detect`로 바꾼다.
- 이유는 두 가지다. `report` 노드가 실패해도 벤치마크 실행이 빠지지 않는다. 벤치마크 스캔이 보고 노드의 시간과 비용을 내지 않는다.
- 두 Flow의 앞 세 노드가 같은지는 테스트로 확인한다.

### 4.2 결과 `finding-reports/1`

```json
{
  "schema": "finding-reports/1",
  "reports": [
    {
      "finding": 1,
      "title": "SQL injection in username lookup",
      "cvss_v3_1": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H",
      "cvss_v4_0": "CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N/VC:H/VI:H/VA:H/SC:N/SI:N/SA:N",
      "cvss_reason": "...",
      "impact": "...",
      "reproduction": "...",
      "remediation": "..."
    }
  ]
}
```

- `finding`은 `vulnerabilities` 결과에서 그 발견의 순번이다. 1부터 센다.
- `title`은 그 발견의 제목을 그대로 옮긴 것이다. 순번이 밀려 다른 발견의 보고가 붙는 일을 검사로 잡기 위해 둔다.
- `cvss_v3_1`과 `cvss_v4_0`은 기본 지표만 담은 벡터 문자열이다. 모델은 지표 값만 고른다. 점수는 모델이 쓰지 않고 muninn이 벡터에서 계산한다. 모델이 직접 계산하면 틀릴 수 있기 때문이다.
- `cvss_reason`은 지표 값을 그렇게 고른 이유다.
- 심각도는 따로 받지 않는다. CVSS 3.1 등급과 CVSS 4.0 등급(`critical`, `high`, `medium`, `low`, `none`)을 둘 다 보여 준다. **[결정]**
- `impact`는 공격자가 얻는 것이다.
- `reproduction`은 요청 예시(메서드, 경로, 파라미터나 본문)와 그때 돌아올 응답이다. 엔드포인트가 없는 발견(예: 코드에 박힌 비밀값)은 요청을 지어내지 않고, 그 결함이 드러나는 코드 경로와 확인하는 방법을 쓴다.
- `remediation`은 바꿀 파일과 줄, 바꾸는 방법, 바꾼 뒤 확인할 것이다.
- 글은 영어로 쓴다. 지금의 결과가 모두 영어이기 때문이다.

### 4.3 검사

결정 0016의 방식을 그대로 쓴다. 걸린 항목은 노드에 최대 2번 돌려보낸다.

- 발견마다 보고가 정확히 하나 있다. 없는 순번과 반복된 순번이 없다.
- 보고의 `title`이 그 순번의 발견 제목과 같다.
- `cvss_v3_1`과 `cvss_v4_0`이 그 버전의 올바른 기본 벡터다. 필수 지표가 모두 있고, 값이 그 지표에 허용된 값이다.
- `cvss_reason`, `impact`, `reproduction`, `remediation`이 비어 있지 않다.
- `vulnerabilities` 결과에 발견이 없으면 `reports`도 비어 있다.

### 4.4 내보내기

- 명령: `muninn run export <RUN> --format sarif [--output <파일>]`. `--output`이 없으면 표준 출력에 쓴다.
- 실행의 마지막 `findings` 결과와, 있으면 `finding-reports` 결과를 읽어 코드로 SARIF를 만든다. 모델을 부르지 않는다.
- 발견은 언제나 모두 내보낸다. 보고는 발견마다 따로 붙인다. 순번과 제목이 맞는 보고가 있는 발견에만 세부를 넣고, 없는 발견은 `level`을 `warning`으로 하고 세부 없이 낸다. 그래서 `finding-reports` 결과가 없는 실행(예전 실행, 보고 노드가 실패한 실행)과 검사 문제가 남은 실행도 내보내진다.
- CVSS 점수와 등급은 내보낼 때 벡터에서 계산한다. 계산한 점수는 FIRST 명세에 실린 예시 벡터의 점수와 같아야 한다. 테스트로 확인한다.
- `findings` 결과가 없는 실행은 오류로 끝낸다.
- 나온 파일은 SARIF 2.1.0 스키마 검사를 통과해야 한다. 이 검사는 테스트와 5절의 확인에서만 한다. `export` 명령은 실행 중에 스키마를 검사하지 않는다.

| SARIF | muninn |
|---|---|
| `runs[0].tool.driver` | 이름 `muninn`과 버전 |
| `runs[0].tool.driver.rules[]` | 발견의 `kind`마다 하나. CWE를 규칙에 적는다 |
| `results[].ruleId` | 발견의 `kind` |
| `results[].level` | SARIF의 `level`은 값이 하나라서 두 CVSS 등급 중 높은 쪽으로 정한다. `critical`이나 `high`면 `error`, `medium`이면 `warning`, `low`나 `none`이면 `note`. 보고가 없으면 `warning` |
| `results[].message.text` | 발견의 제목과 이유 |
| `results[].locations[0]` | 발견의 위치. 소스 루트 기준 상대 경로와 줄 |
| `results[].relatedLocations` | 발견의 근거 줄 |
| `results[].properties` | `cwe`, `endpoint`, `cvss_v3_1`과 `cvss_v4_0`(각각 벡터, 점수, 등급), `cvss_reason`, `impact`, `reproduction`, `remediation` |

SARIF에는 영향과 재현 방법을 넣는 표준 칸이 없어서 `properties`에 넣는다. 사용자가 이 모양의 시안을 봤다.

### 4.5 바뀌는 것과 그대로인 것

- 벤치마크는 마지막 `findings` 결과만 채점한다(`benchmarks/scoring/runs.py`). 벤치마크 스캔은 `detect` Flow로 돌아서 보고 노드를 거치지 않는다. 그래서 점수와 벤치마크 비용은 그대로다.
- `scan` Flow 한 번의 시간과 비용은 늘어난다. 보고 노드가 코드를 읽기 때문이다. 얼마나 느는지는 5절의 확인 실행에서 잰다.
- 예전 실행은 그대로 보이고 내보내진다.

## 5. 완성 조건

마일스톤을 닫기 전에 실제 앱(VAmPI)으로 확인한다.

1. `muninn run start vampi --flow scan`이 끝까지 돌고, 모든 발견에 보고가 하나씩 있으며, `report` 노드에 남은 검사 문제가 없다.
2. 그 실행을 `muninn run export <run> --format sarif`로 내보낸 파일이 SARIF 2.1.0 스키마 검사를 통과한다. 결과 수가 발견 수와 같고, 결과마다 `properties`에 두 CVSS 점수와 영향, 재현 방법, 고치는 법이 있다.
3. `muninn bench run --run <run>`이 그 실행을 채점한다.
4. 보고 노드가 생기기 전의 VAmPI 실행 하나도 내보내진다.
5. 보고 노드의 시간과 비용을 이전 `report` 노드와 나란히 적는다.
6. `muninn bench scan vampi --set dev --again`으로 만든 실행에는 `report` 노드가 없고, `muninn bench run --run`이 그 실행을 채점한다.

## 6. Issue로 쪼개기

1. `run export --format sarif`: 지금 있는 발견만 SARIF로 낸다.
2. `detect` Flow를 더하고 `bench scan`의 기본 Flow로 한다.
3. CVSS 3.1과 4.0 벡터를 검사하고 점수와 등급을 계산하는 코드.
4. `finding-reports/1` 결과와 검사, `report` 노드의 새 프롬프트, `scan` Flow 변경.
5. 내보내기에 보고의 내용을 넣는다(`level`과 `properties`).

## 7. 빌더 몫

- SARIF 스키마 검사를 테스트에서 하는 방법. 테스트는 네트워크를 쓰지 못하므로 스키마 파일을 저장소에 둔다.
- 규칙 id와 CWE를 적는 정확한 모양, 파일 경로의 기준(`uriBaseId`).
- `run show`에 두 CVSS 점수를 보여 줄지.
- CVSS 점수 계산을 라이브러리로 할지 직접 구현할지. 후보는 Red Hat의 `cvss` 패키지다(3.6, CVSS 2, 3, 4 지원, LGPLv3+). 실행 의존성을 더하면 결정 파일로 남긴다.
- 프롬프트 문구.

## 8. 나중

- Markdown과 플랫폼별 양식으로 바꾸기, `--format json`, SARIF `fixes`, GitHub 코드 스캔용 필드, CVSS의 위협 지표와 환경 지표.
- 발견이 아주 많을 때 보고 노드를 발견마다 나눠 돌리기.
- 보고 노드가 실패해도 실행을 성공으로 끝내는 선택 노드.
