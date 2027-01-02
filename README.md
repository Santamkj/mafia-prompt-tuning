# Mafia Prompt Tuning

Mafia Simulation용 공개 합성 검증 저장소입니다. 합성 프롬프트 후보 생성은 Python 표준 라이브러리로 실행하고 데이터베이스 검증에는 메모리 PostgreSQL을 사용합니다. 방문자의 로그와 실험 프롬프트, 운영 키는 별도 비공개 시스템에서 관리합니다.

```sh
python -m unittest discover -s tests -v
python -m tuning --fixture fixtures/logs.json --baseline fixtures/defaults.ko.json --language ko --out out
npm ci --prefix tests/postgres --ignore-scripts --no-audit --no-fund --omit=optional
npm test --prefix tests/postgres
```

- Unity 실행 없이 동작합니다. 실제 모델이나 외부 데이터베이스 접속은 하지 않습니다.
- SQLite는 분당 2회·6,000토큰, 일일 12회·36,000토큰, 월간 240회·720,000토큰이라는 공통 예약 한도를 관리합니다. 모델 사용은 기본 차단입니다. 테스트에서만 가상의 무료 모델을 등록합니다. 외부 API를 실제로 호출하는 어댑터는 없습니다.
- 러너 시간 원장은 일일 12분과 월간 360분을 검사합니다. 공개 합성 검증에는 표준 `ubuntu-slim` 러너를 쓰며, 작업은 300초를 예약하고 5분 제한을 둡니다. 여러 실행에 공통 한도를 적용하려면 공유 원장이 필요합니다.
- 같은 게임의 이전 확정 투표 기록과 NPC가 이후에 말한 자기 투표를 비교합니다. 불일치가 두 판 이상에서 발견되면 허용된 대화 프롬프트 필드 한 개의 수정 후보를 만듭니다. 형식과 변경 범위를 검사하지만 모델의 자연스러움 개선은 측정하지 않습니다.
- 결과 파일은 로컬 또는 러너 임시 폴더에만 생성됩니다. 기준 파일이나 게임 저장소를 수정하지 않고, 테스트 후보는 활성화 대기 상태로 남습니다.

공개 저장소의 **Synthetic tuning cycle**은 관련 코드·합성 자료·SQL이 main에 반영될 때와 매주 월요일 오전 10시 17분(한국 시간)에 실행됩니다. main에서 수동 실행도 가능합니다. 한국어와 영어 후보를 각각 만들며, 새 합성 세션이 후보를 받아야 해당 언어의 평가 회차만 Clear되는지 검증합니다. 별도 메모리 PostgreSQL에 현재 SQL 전체를 처음부터 적용해 동의 철회, 무료 사용량 제한, 발행 승인과 Clear 범위도 검사합니다. 작업 요약에는 합성 검증 결과만 남깁니다. 워크플로에 부여한 권한은 저장소 읽기입니다.

같은 워크플로의 `session-activation` 작업은 지정한 웹 검증 커밋의 서버를 루프백에 띄우고 `tests/activation_e2e.py`로 임시 PostgreSQL과 연결합니다. 이미 만들어진 세션, 다른 언어의 세션, 저장소가 바뀐 경우에는 기록이 남고, 승인된 팩과 일치하는 새 게임이 만들어졌을 때는 해당 평가 회차만 지워지는지 확인합니다. 실제 운영 계정과 모델 호출은 필요하지 않습니다.

## 합성 평가 점수 재생

```sh
python -m tuning --fixture fixtures/logs.json --baseline fixtures/defaults.ko.json --language ko --scorecard scorecard.json --out scored-out
```

합성 점수 묶음은 `synthetic: true`, `benchmark_revision`에 고정 평가기 커밋 `2ee6cb6bd46d0d46fec83fa221a4cc21898143b7`, 그리고 `rounds`에 `baseline`, `previous`, `current` 회차를 넣습니다. 각 회차에는 고유 `round_id`, 순서 `sequence`, 언어·페이즈·게임 모델·룰·기본 프롬프트 버전·채점기·기준표 버전을 담은 `cohort`, 그리고 `games`가 있습니다. 게임의 `annotation`에는 벤치마크 1.0의 항목 ID, 페이즈, 1~5점 네 항목과 오류 표시만 넣습니다. 필드와 값 예시는 `tests/test_feedback.py`의 `scorecard`에서 확인할 수 있습니다.

완주 및 채점된 게임이 각 회차 10판 이상이고 유효 채점률이 95% 이상이어야 합니다. 발화량과 관계없이 각 게임의 평균에 같은 비중을 주며, 두 회차 연속 기준보다 0.3점 이상 떨어진 항목이 있으면 피드백 대상으로 판정합니다. 낮 대화의 `mafia_relevance`는 참고 지표로 집계합니다. 표본 부족이나 한 회차만 하락한 경우 큐를 유지하고 후보 생성을 보류합니다.

이 경로는 고정 합성 점수를 재생합니다. 기존 벤치마크 실행, 실제 응답의 품질 비교, 자동 병합과 배포는 별도의 검증 단계입니다.

## 내보낸 대화의 비공개 로컬 평가

평가 제출에 동의한 게임의 대화 NDJSON을 운영자 PC의 임시 폴더에서 읽습니다. 게임 한 판에서 공개 NPC 대화 한 건과 같은 일차의 앞선 대화 최대 다섯 건을 표본으로 뽑습니다. 참가자 발언, 식별 가능한 참가자 대화, 프롬프트 원문은 평가 요청에서 제외합니다. 기존 벤치마크의 네 가지 항목을 평가용 로컬 Ollama 모델로 채점하고, 결과에는 가명화한 게임·표본 ID와 점수만 남깁니다. 입력은 최대 1MB, 한 번에 최대 12판이며, 순차 호출은 120초 이내에서 시작합니다.

평가 전에 Ollama를 `OLLAMA_NO_CLOUD=1`로 실행하고 설치한 `llama3.1:latest`의 전체 지문을 `/api/tags`에서 확인합니다. 원본 게임 체크아웃은 고정 벤치마크 커밋을 읽는 데 사용합니다. 일반 웹 요청의 투표 평가 제출에는 대화가 포함되지 않으므로, 이 경로에서는 별도 동의를 받은 로컬 내보내기 파일이 필요합니다.

```powershell
python -m tuning.local_quality score --export "$env:TEMP/baseline.ndjson" --out "$env:TEMP/baseline-scores.json" `
  --game-root $gameProject --language ko --group day --default-version <버전> --fingerprint <지문> `
  --game-model <게임에-쓴-모델> --ruleset <룰셋-버전> --judge-digest <로컬-평가-모델-지문> --sequence 1
python -m tuning.local_quality compare --language ko --baseline "$env:TEMP/baseline-scores.json" `
  --previous "$env:TEMP/previous-scores.json" --current "$env:TEMP/current-scores.json"
```

비교에는 기준 회차와 연속 두 회차가 필요합니다. 게임을 중복 사용할 수 없고, 언어·페이즈·게임 모델·룰셋·프롬프트 버전과 지문·평가 모델이 같아야 합니다. 한 회차당 완주 채점 10판과 95% 유효 점수를 기준으로 피드백 여부를 판단합니다. 실험 팩은 `--source experiment --default-fingerprint <기본-팩-지문>`으로 분리해 평가합니다. 이 명령의 결과는 평가 판단까지이며 운영 프롬프트 발행과 큐 정리는 별도 검증을 거칩니다.

### 게임 접속과 독립된 보관 기한 정리

`sql/009-sweep-queue-retention.sql`을 적용하고, 비공개 실행 환경의 예약 작업에서 `python -m tuning.retention`을 실행합니다. 권장 주기는 1시간이며, 계정에는 `mafia_queue` 스키마의 `USAGE`와 `run_queue_retention()` 실행 권한만 부여합니다. `MAFIA_TUNING_MAINTENANCE_DATABASE_URL`은 해당 계정으로 연결하는 비밀 설정입니다. 실행 결과에는 상태만 남습니다.

제출 후 14일이 지난 기록은 평가에서 제외되며 예약 작업 또는 다음 큐 처리에서 본문이 지워집니다. 만료된 자료가 포함된 진행 중 회차는 취소되고, 아직 유효한 동반 자료는 다음 평가를 위해 대기열로 돌아갑니다. 예약 작업이 마지막으로 성공한 뒤 2시간이 지나면 신규 제출이 보류됩니다. 기존 제출은 같은 세션에서 확인하거나 철회 코드로 철회할 수 있습니다.

### 비공개 운영 연결 검사

`sql/012-operational-readiness.sql`까지 적용한 뒤 비공개 작업 환경에서 `python -m tuning.operational_readiness`를 실행합니다. 아래 연결값은 TLS 서버 인증서를 검증할 수 있는 PostgreSQL 연결 문자열을 사용합니다. 검사 명령은 한 DB의 서로 다른 로그인 6개인지, 각 계정의 실행 권한이 정해진 범위인지, 예약 정리가 최근에 성공했는지 확인합니다. DB와 계정의 실제 식별값이나 접속 문자열은 출력하지 않습니다.

| 역할 | 연결값 | 업무별 실행 권한 |
|---|---|---|
| 제출 | `MAFIA_TUNING_INTAKE_DATABASE_URL` | `issue_consent`, `accept_batch`, `revoke_consent` |
| 정리 | `MAFIA_TUNING_MAINTENANCE_DATABASE_URL` | `run_queue_retention` |
| 평가 | `MAFIA_TUNING_EVALUATION_DATABASE_URL` | `lease_quality_round`, `read_quality_candidate_round`, `approve_quality_candidate` |
| 발행 | `MAFIA_TUNING_PUBLISH_DATABASE_URL` | `read_quality_release`, `record_bound_publication` |
| 적용 확인 | `MAFIA_TUNING_ACTIVATION_DATABASE_URL` | `read_bound_publication`, `confirm_bound_publication` |
| 롤백 | `MAFIA_TUNING_ROLLBACK_DATABASE_URL` | `read_rollback_publication`, `read_bound_rollback`, `fence_bound_rollback` |

여섯 역할 모두 `mafia_queue` 스키마 `USAGE`와 `check_operational_role(text)`, `read_operational_identity()` 실행 권한을 사용합니다. 평가·발행·적용 확인·롤백 명령을 개별 실행할 때는 해당 역할의 연결값을 그 프로세스의 `MAFIA_TUNING_DATABASE_URL`로 전달합니다.

### 채점한 게임을 비공개 회차에 연결

`sql/006-lease-scored-round.sql`은 이전 마이그레이션 001~005를 마친 비공개 큐에서 적용합니다. 대화 품질 평가와 별도로 웹 게임의 평가 제출에도 동의한 게임이 대상입니다. 현재 회차에서 실제 채점에 반영된 완주 게임 10~12판의 가명 ID를 같은 언어·기본 버전·지문으로 대조합니다. 한 판이라도 제출을 철회했거나 만료됐거나 다른 회차에서 사용 중이면 전체 묶음이 대기 상태를 유지합니다. 실험 팩과 기준·이전 회차는 이번 Clear 대상에 포함하지 않습니다.

비공개 실행 환경에 Psycopg와 `MAFIA_TUNING_DATABASE_URL`을 설정합니다. 전용 평가 계정에는 스키마 `USAGE`와 `lease_quality_round(uuid,text,text,text,text,text[])` 실행 권한만 부여합니다. 회차 UUID는 표준 입력으로 전달하며, 동의 게임의 식별값이나 점수는 콘솔에 출력하지 않습니다.

```powershell
$roundId | python -m tuning.quality_round --language ko --baseline "$env:TEMP/baseline-scores.json" `
  --previous "$env:TEMP/previous-scores.json" --current "$env:TEMP/current-scores.json"
```

반복 하락 기준을 통과한 회차만 잠급니다. 프롬프트 후보의 품질 검증, 발행 커밋 등록, 새 게임의 적용 확인을 거쳐야 해당 회차를 비울 수 있습니다. `tests/quality_round.sql`은 임시 PostgreSQL에서 권한, 중복 실행, 실험 팩과 타 언어 자료 제외, 철회 후 재평가, Clear 범위를 검사합니다.

## 로컬 모델로 후보 응답 비교

Python에 PyYAML이 설치되어 있어야 하고, .NET 10 SDK와 원본 게임의 체크아웃이 필요합니다. 원본 저장소에서 실제 `PromptFactory`와 고정 커밋의 벤치마크 채점기를 읽습니다. 로컬 Ollama에 `qwen2.5:latest`와 `llama3.1:latest`가 있어야 합니다.

```powershell
$gameProject = 'C:/path/to/MafiaSimulation'
dotnet build tools/replay/PromptRenderer.csproj -c Release "-p:MafiaSourceRoot=$gameProject"
python -m tuning.replay --game-root $gameProject --renderer tools/replay/bin/Release/net10.0/PromptRenderer.dll --port 18946 --out "$env:TEMP/mafia-replay"
```

영어 세 장면을 검사할 때는 `--language en`을 추가하고 별도 출력 폴더를 사용합니다. 언어마다 해당 Unity 프롬프트 에셋을 읽습니다. 영어 채점은 기존 평가표와 점수 범위를 사용하고, 평가 대상과 자연스러운 말투를 판단하는 기준 대화를 영어판으로 지정합니다. 한국어와 영어 점수는 따로 비교합니다.

`--local-contextual`은 고정된 사실 응답과 허용 목록의 후속 발화를 붙인 응답을 비교합니다. 설치된 로컬 모델은 후속 발화의 선택지만 고릅니다. 평가 결과에는 실제 사용한 선택지와 고정 사실 상태를 따로 남깁니다.

실행 전 `OLLAMA_NO_CLOUD=1`과 `OLLAMA_HOST=127.0.0.1:18946`로 Ollama를 시작합니다. 공개 투표 기록, 기권 기록, 기록 없음의 세 합성 장면에서 응답을 각각 한 번 생성합니다. 후보 입력은 기존 장면에 동일 화자·일차의 공개 투표 상태를 JSON으로 추가합니다. 명시적인 투표 질문에는 서비스의 공개 투표 응답 규칙으로 최종 발화를 만듭니다. 별도 모델의 평가기에는 응답의 버전 표시를 제거하고 같은 공개 문맥을 제공합니다.

`report.json`에 장면별 최종 응답, 후보 모델의 원응답, 평가 점수와 근거, 모델 식별값이 남습니다. 이 소규모 비교는 다음 평가 대상을 고르는 데 사용합니다. 자동 게시 수락이나 전체 게임의 품질 결론은 별도의 검증이 필요합니다.

`--openai-config`에 기존 비공개 Provider 설정의 경로를 주면, 같은 세 장면에서 고정 문장과 맥락에 맞는 후속 발언을 붙인 문장을 비교합니다. 생성에 `gpt-6-luna`를 최대 6회 호출하며, 채점은 위의 로컬 Ollama에서 실행합니다. 기본 실행은 로컬 생성으로 진행됩니다. 보고서에는 호출 수와 반환된 토큰 집계만 남기며 설정 파일과 키는 보고서에 포함하지 않습니다.

## 로컬 합성 평가 큐

`python -m tuning.queue --db out/queue.sqlite3 --help`로 제출·회차 잠금·실패 후 반환·철회·상태 조회 명령을 확인할 수 있습니다. 언어와 기본 프롬프트 버전이 같은 합성 묶음만 한 번에 잠급니다. 잠금이 만료되거나 회차에 포함된 자료를 철회하면 나머지 묶음은 다시 대기 상태가 됩니다.

### 합성 게임까지 연결한 검증

```sh
mkdir -p out
python -m tuning.cycle --db out/queue.sqlite3 seed ko fixture-v12 fixtures/defaults.ko.json
python -m tuning.cycle --db out/queue.sqlite3 start-game fixture-old-game ko
python -m tuning.queue --db out/queue.sqlite3 enqueue fixture-01 ko fixture-v12
python -m tuning.queue --db out/queue.sqlite3 enqueue fixture-02 ko fixture-v12
python -m tuning.cycle --db out/queue.sqlite3 prepare ko fixtures/logs.json out/evaluation
python -m tuning.cycle --db out/queue.sqlite3 publish LEASE_ID
python -m tuning.cycle --db out/queue.sqlite3 start-game fixture-new-game ko
python -m tuning.cycle --db out/queue.sqlite3 confirm LEASE_ID fixture-new-game
python -m tuning.queue --db out/queue.sqlite3 status
```

`LEASE_ID`는 `prepare`가 출력합니다. 후보 생성과 기본값 변경 후에도 묶음은 대기 중입니다. `start-game`은 현재 기본 프롬프트의 실제 내용과 버전을 새 합성 세션에 저장합니다. `confirm`은 저장된 세션과 현재 기본값을 대조해 같은 후보를 읽은 회차만 완료 처리합니다. 이전 세션 ID를 다시 사용하면 그 세션은 이전 프롬프트를 그대로 읽습니다. 늦게 받은 묶음은 대기하고, 처리 완료·철회·만료된 ID는 중복 제출을 막기 위한 기록으로 남습니다.

`prepare`에 `--scorecard`를 주면 현재 점수 묶음의 게임 ID와 기본 버전이 잠긴 회차와 일치할 때만 점수를 사용합니다. 전체 검증은 한 SQLite 파일에 영속화된 합성 세션을 대상으로 합니다. 실제 게임과 비공개 운영 저장소는 별도 연결이 필요합니다.

## 공개 게임의 기본 팩 확인

`Verify public prompt default` Actions에 승인된 릴리스의 언어·버전·지문을 입력합니다. 같은 검증을 로컬에서 실행하려면 `python -m tuning.runtime ko <version> <fingerprint> --published-manifest`를 사용합니다. 이 모드에서는 Pages의 발행 파일과 Render가 파일을 읽은 상태도 확인합니다.

현재 공개 기본값을 먼저 읽고, 새 게임을 만든 뒤 세션 인증으로 사용 중인 버전과 지문을 확인합니다. 종료 직전 기본값을 한 번 더 읽어 검사 도중 전환이나 롤백이 있었는지 확인합니다. 검증용 게임은 모델 추론을 호출하지 않으며 확인이 끝나면 종료합니다. 출력에는 검증 결과와 공개 팩 정보만 포함됩니다. 이 결과는 운영 큐와 연결하기 위한 확인 단계이며, 현재 합성 큐의 삭제는 기존 합성 회차 검사에서 검증합니다.

프롬프트 업데이트 전 `python -m tuning.release --base <현재-팩> --proposed <후보-팩> --language ko --version <새-버전> <커밋의-변경-경로들>`로 변경 범위를 검사할 수 있습니다. 이 단계에서는 승인된 투표 응답 지침을 한 언어의 `dialogue`에 한 번 추가하고 팩 버전을 바꾸는 변경만 허용합니다. 게임 로직, 다른 언어, 구형 웹 빌드용 기준 팩을 건드리면 실패합니다.

PR 검사에서는 `python -m tuning.git_release --repository <체크아웃> --baseline <대상-커밋-SHA> --proposed <후보-커밋-SHA> --language ko --version <버전>`을 실행합니다. 검사는 현재 브랜치의 편집 파일이나 입력받은 경로 목록 대신 두 Git 커밋의 실제 변경을 확인합니다. 롤백 요청에는 같은 옵션에 `--restore-from <이전에-운영-적용을-확인한-커밋-SHA>`를 추가합니다. 해당 언어의 이전 버전과 대화 문구만 복구할 수 있습니다. 이 검사는 커밋을 만들거나 원격 저장소에 쓰지 않습니다.

공개 사이트의 `mafia-simulation/prompt-release.json`으로 승인된 규칙을 선택할 수 있습니다. 팩 버전과 규칙 이름만 담고 실제 지시 문구는 서버에 고정합니다. 웹 페이지에서 이 파일이 게시된 뒤 서버에서 새로 읽을 때까지 기존 버전이 적용될 수 있습니다. 새 게임에서 실제로 적용된 버전·지문이 예상값과 일치해야 큐 확인을 진행합니다.

`python -m tuning.prepare_release --base <현재-발행-파일> --base-version <현재-기본-버전> --language ko --out <새-후보-파일>`은 해당 언어의 현재 버전이 일치하는 경우에만 승인된 규칙을 담은 후보 파일을 만듭니다. 동일한 규칙의 중복 적용과 기존 파일 덮어쓰기를 거부합니다. 후보 파일은 다음 단계에서 지문과 커밋 범위를 검증합니다.

게시 전에는 `dotnet run --project tools/prompt-preview -c Release "-p:MafiaSourceRoot=<배포한-webBuild-소스-루트>" -- <기본-팩-JSON> <발행-파일-JSON>`으로 예상 지문을 계산합니다. 실제 배포에 사용한 서버의 검증·지문 코드를 사용하며, 두 로컬 파일만 읽습니다. 출력은 언어별 버전·지문으로 제한합니다.


### 운영 회차를 비우기 전 발행 확인

`python -m tuning.publication_proof --repository <웹-게시-저장소-체크아웃> --baseline <발행-커밋의-부모-SHA> --proposed <승인한-발행-커밋-SHA> --language ko --version <승인-버전> --fingerprint <승인-지문>`으로 운영 적용을 확인합니다. 체크아웃에는 현재 공개 저장소 main부터 발행 커밋까지의 이력이 있어야 합니다. 이 명령은 발행 파일 하나만 바뀌었는지를 검사하고, 승인 커밋이 실제 게시 브랜치 이력에 있으며 같은 언어에서 중간에 롤백되지 않았는지 확인합니다. Pages의 선택과 새 게임의 기본 팩이 일치하고 검사 전후 게시 브랜치가 같을 때만 결과를 반환합니다.

`--restore-from`으로 실행한 결과는 `operation: rollback`으로 표시합니다. 운영 워커는 승인 상태와 버전·지문을 보관한 회차에서 현재 `release` 확인을 얻었을 때만 그 회차의 Clear를 시도합니다. 이 명령은 큐 변경이나 권한 부여 없이 공개 읽기와 무료 검증용 세션만 사용합니다.

비공개 큐에서 사용하는 연결은 `sql/005-bind-release-activation.sql`과 `python -m tuning.round_activation --repository <웹-게시-저장소-체크아웃>`에 있습니다. 새 데이터베이스에는 이 저장소의 `sql/` 아래 마이그레이션을 번호순으로 적용합니다. 이미 사용 중인 데이터베이스에는 적용 이력을 확인한 뒤 다음 번호부터 승인된 관리자 계정으로 적용합니다. 운영용 계정은 공개 워크플로와 분리하고, 비공개 실행 환경의 `MAFIA_TUNING_DATABASE_URL`과 Psycopg, 서버 이름과 인증서를 검증할 수 있는 TLS 신뢰 설정을 사용합니다. 대상 회차 UUID는 표준 입력으로 읽고 결과에는 상태만 출력합니다.

발행 역할에는 `record_bound_publication`과 `cancel_bound_publication` 실행 권한을, 적용 확인 역할에는 `read_bound_publication`과 `confirm_bound_publication` 실행 권한을 부여합니다. 각 역할에 스키마 사용 권한을 부여하며 큐 테이블 직접 조회·수정은 관리자 권한으로 분리합니다. 발행 기록에는 평가한 기본 버전·지문과 후보 버전·지문, 발행 커밋과 부모를 묶습니다. 같은 발행 커밋을 다른 회차가 재사용하지 못하도록 회차 정리 후에도 공개 커밋 ID만 보관합니다. 적용 확인을 기다리는 발행을 자동으로 되돌릴 때는 Git 변경 전에 `cancel_bound_publication`으로 해당 건을 취소합니다. 적용 확인이 진행 중이었더라도 최종 거래에서 취소 또는 만료된 회차는 지울 수 없으며, 남은 기록은 다음 평가에 다시 쓸 수 있습니다.

`tests/round_activation.sql`은 빈 로컬 PostgreSQL에 001~005를 적용한 상태에서 합성 회차로 실행하는 검사입니다. 발행 역할과 적용 확인 역할의 권한, 발행 커밋 불일치, 롤백·동의 철회·만료, 해당 회차만 Clear하는 동작을 확인한 뒤 합성 변경을 되돌립니다.


### 발행 후보의 실제 대화 입력 비교

`python -m tuning.replay_manifest --renderer <PromptPreview.dll> --catalog <운영-기본-팩> --baseline <현재-발행-파일> --candidate <후보-발행-파일> --language ko --version <후보-버전>`은 참가자가 NPC에 말을 거는 세 가지 합성 장면에서 서비스와 같은 프롬프트를 렌더링합니다. 공개 투표 대상, 기권, 기록 없음에 대해 장면·공개 기억·시스템 프롬프트를 고정합니다. 두 팩 사이에 허용한 대화 지침 한 문장과 그 경계의 공백만 달라지는지 확인하고, 결과에는 두 실제 팩의 버전과 지문, 장면별 입력 지문을 출력합니다.

`--benchmark-root <고정-벤치마크-커밋이-있는-게임-저장소>`를 추가하면 설치된 로컬 모델로 각 응답을 생성하고 기존 벤치마크로 채점합니다. `OLLAMA_NO_CLOUD=1`로 시작한 로컬 서버를 쓰고 필요하면 `--ollama-port`로 포트를 지정합니다. 채점기는 기준·후보 표시 없이 응답을 보고 자연스러움, 게임 관련성, 반응성, 사회적 추론과 투표 사실 일치 여부를 평가합니다. 결과에는 응답 원문 대신 점수와 호출 수를 남깁니다. 세 장면의 채점이 모두 완료되고 후보의 투표 사실이 3/3을 유지하며 품질 항목이 하락하지 않고 하나 이상 개선된 경우에만 확대 평가로 넘깁니다. 운영 승격에는 별도의 품질·권한 검증이 필요합니다.

### 평가 회차의 발행 후보 승인

`sql/007-approve-quality-candidate.sql`은 대화 품질로 잠근 회차에서 승인한 후보의 버전·지문·Git 커밋·부모 커밋을 발행과 연결합니다. 평가자에게는 `read_quality_candidate_round(uuid)`와 `approve_quality_candidate(uuid,text,text,text,text,text,text,text)` 실행 권한을 부여하고 발행자와 분리합니다. 대화 원문과 채점 근거는 승인 테이블에 저장하지 않습니다.

아래 명령은 잠근 회차의 기본 팩이 공개 웹의 새 세션에서도 실제로 적용되는 것을 확인하고, 해당 언어에 허용된 프롬프트 변경으로 후보 커밋을 만듭니다. 현재 체크아웃과 스테이징을 그대로 두고 로컬 후보 브랜치에만 저장합니다. 같은 기준 커밋과 언어로 다시 실행하면 같은 후보를 사용합니다.

```powershell
$roundId | python -m tuning.quality_draft --repository <웹-게시-저장소>
```

후보 준비 결과의 `parent`, `commit`, `version`을 아래 검사에 전달합니다.

```powershell
$roundId | python -m tuning.quality_candidate --repository <웹-게시-저장소> --parent <현재-main-커밋> `
  --commit <발행-파일만-수정한-후보-커밋> --version <후보-버전> `
  --renderer <PromptPreview.dll> --benchmark-root <원본-게임-저장소>
```

서비스에서 쓰는 기본 팩과 발행 파일을 해당 Git 커밋에서 읽어 검사합니다. 낮 대화의 투표 대상·기권·기록 없음 사례를 직접 질문과 후속 질문에서 각각 비교합니다. 후보는 해당 언어 6개 장면에서 투표 사실을 모두 맞히고 각 질문 유형의 품질 항목 평균이 하락하지 않으며, 전체에서 한 항목 이상 0.3점 이상 개선되어야 합니다. 로컬 모델을 사용하며, 토론 회차에는 이 낮 대화 후보를 적용하지 않습니다.

검사 전후 공개 `main`이 평가한 부모 커밋과 일치해야 하며, 승인 거래에서도 회차의 만료와 철회를 확인합니다. 이 명령은 승인 여부만 기록합니다. 실제 발행에는 별도 발행 역할과 해당 승인 커밋이 필요하고, Clear에는 새 공개 세션이 그 팩을 읽었다는 확인이 추가로 필요합니다.

### 승인 커밋 발행

`sql/008-read-quality-release.sql`을 적용한 비공개 큐의 발행 계정에는 스키마 `USAGE`, `read_quality_release(uuid,boolean)`, `record_bound_publication(uuid,text,text,text,text,text,text,text)` 실행 권한을 부여합니다. 이 계정은 승인 정보만 읽으며, 평가 승인과 Clear는 별도의 계정이 담당합니다.

```powershell
$roundId | python -m tuning.quality_publish --repository <웹-게시-저장소>
$roundId | python -m tuning.quality_publish --repository <웹-게시-저장소> --apply
```

첫 번째 명령은 게시 가능 여부를 확인합니다. 두 번째 명령은 승인한 직계 자식 커밋을 `Santamkj/ProjectArchive.github.io`의 `main`에만 반영합니다. 발행 파일의 변경 범위와 원격 부모 커밋을 다시 확인하고, 푸시 직전 회차의 철회와 만료를 검사합니다. 네트워크 응답을 잃은 경우에는 공개 브랜치에서 해당 커밋을 확인합니다. 기록을 비우는 작업은 별도 적용 확인 명령에서 수행합니다.

비공개 예약 작업은 발행·적용 확인용 연결값을 각각 설정하고 승인된 회차 UUID를 표준 입력으로 넘겨 `python -m tuning.release_tick --repository <웹-게시-저장소> --apply`를 실행할 수 있습니다. 두 계정의 권한과 보관 기한 정리 상태가 적합하면 게시 후 새 게임을 한 번 확인합니다. 반영이 진행 중이면 상태를 남기고 종료합니다. 다음 실행에서 같은 회차를 이어서 확인하며, 모델 추론 호출은 발생하지 않습니다.

### 한 언어만 복구하는 롤백 후보

`sql/010-read-rollback-publication.sql`을 적용한 운영 DB의 롤백 조회 계정에는 스키마 `USAGE`와 `read_rollback_publication(uuid)` 실행 권한을 부여합니다. 이미 발행된 후보는 동의 철회로 평가 회차가 취소된 뒤에도 연결된 커밋으로 조회할 수 있습니다.

```powershell
$roundId | python -m tuning.rollback_draft --repository <웹-게시-저장소>
```

공개 브랜치에 해당 회차의 발행이 남아 있을 때만, 발행 직전의 언어 설정을 되돌리는 후보를 로컬에 만듭니다. 다른 언어는 현재 공개 브랜치의 설정을 사용합니다.

실제 게시에는 `sql/011-fence-bound-rollback.sql`과 `read_bound_rollback(uuid)`, `fence_bound_rollback(uuid,text,text)` 실행 권한을 갖는 별도 롤백 계정이 필요합니다. 첫 명령은 게시 가능 여부를 확인합니다. 두 번째 명령은 검증한 프롬프트 파일의 롤백만 게시합니다.

```powershell
$roundId | python -m tuning.rollback_publish --repository <웹-게시-저장소> --commit <롤백-후보-커밋>
$roundId | python -m tuning.rollback_publish --repository <웹-게시-저장소> --commit <롤백-후보-커밋> --apply
```

적용 확인을 기다리던 회차는 푸시 전에 취소되어 유효한 자료가 대기열로 돌아갑니다. 새 공개 게임에서 이전 기본 팩의 버전과 지문을 확인하면 `rolled_back`을 반환합니다. Pages 반영이 진행 중이면 같은 커밋으로 상태를 다시 확인할 수 있습니다. 이 명령은 회차 Clear를 실행하지 않습니다.
