# env-sync

`.env.example` 에 새 설정 항목이나 주석이 추가되었을 때, 기존 `.env` 의 값과 커스텀 항목을 보존하면서 안전하게 병합해 주는 CLI 도구입니다 (Python 3.9+ 표준 라이브러리 전용, 외부 패키지 없음).

## 설치

```bash
# ~/.local/bin/env-sync 심볼릭 링크 설치
./install.sh

# 설치 미리보기 / 제거
./install.sh --dry-run
./install.sh --uninstall
```

설치 없이 바로 실행할 수도 있습니다:

```bash
python3 -m env_sync --help
./bin/env-sync --help
```

## 주요 사용법

```bash
# 현재 디렉터리의 .env.example → .env 병합 미리보기 (실제 파일 변경 없음)
env-sync --dry-run --verbose

# .env.bak(0600) 백업 생성 후 병합
env-sync

# 다른 프로젝트 디렉터리 지정
env-sync ~/my-project

# 파일 경로 직접 지정
env-sync --example ./.env.template --target ./.env.local

# 기존 .env 본문은 전혀 건드리지 않고 누락된 항목만 파일 끝에 추가
env-sync --mode append
env-sync --mode append --active-only   # 주석 전용 옵션 키 제외

# 동기화 필요 여부 확인 (미동기화 시 exit 1, 파일 쓰기 없음)
env-sync --check
env-sync --json

# 백업 생략 또는 백업 경로 지정
env-sync --no-backup
env-sync --backup ./backups/.env.bak
```

## 동작 방식 및 안전장치

- **기존 `.env` 값 완전 보존**: 따옴표(`'...'`, `"..."`), 멀티라인 문자열, URL/JSON 내 `#` 포함 값, 인라인 주석, `export KEY=VALUE`, 의도적 빈 값 오버라이드(`KEY=`)를 그대로 유지합니다.
- **주석 해제 키 & 백업 주석 보존**: `.env.example` 에서 `# KEY=...` 로 주석 처리되어 있지만 사용자가 `.env` 에서 활성화해 둔 키(`uncommented_kept`)는 제자리에 유지하며, 사용자가 주석 처리해 둔 값이나 백업 주석도 잃지 않습니다.
- **커스텀 키 보존**: `.env.example` 에 없는 사용자 정의 키나 다중 프로필 키(`__WORK`, `__OPS` 등)는 하단 `# --- Preserved custom entries (not in .env.example) ---` 섹션에 자동 보존됩니다.
- **시크릿 미노출**: stdout / stderr / `--verbose` / `--dry-run` / `--check` / `--json` 어디에도 실제 `.env` **값**을 출력하지 않고 키 이름과 개수만 표시합니다.
- **원자적 저장 · 권한 · 멱등성**: 업데이트 전 `.env.bak` (`0600`)을 생성하고, 임시 파일 `fsync` + `os.replace` 로 원자적으로 기록하며 기존 파일 권한(신규 생성 시 `0600`)을 유지합니다. 같은 상태에서 재실행하면 `up_to_date` 로 변경 없이 종료됩니다.

## 테스트 실행

```bash
python3 -m unittest discover -s tests -v
```
