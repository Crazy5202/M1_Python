#!/bin/sh
# Подготовка тома и запуск API в контейнере.
#
# Первый старт создаёт схему БД и локальный конфиг токенов, если их ещё нет.
# Токены печатаются один раз в stderr, чтобы их можно было сохранить у себя;
# в БД и журналы они не попадают.
set -eu

DB="${SCHOOL_DB:-/data/app.db}"
AUTH="${SCHOOL_AUTH_CONFIG:-/data/auth.json}"

if [ ! -f "$AUTH" ]; then
    echo "auth config not found at $AUTH; issuing demo tokens (dev only)" >&2
    school-lab add-user --role teacher --user-id teacher-1 \
        --assignment assignment-01 --assignment assignment-02 --assignment assignment-03 \
        --auth-config "$AUTH" >&2
    school-lab add-user --role student --user-id student-1 \
        --student-id student-001 --auth-config "$AUTH" >&2
fi

if [ ! -f "$DB" ]; then
    school-lab init-db --db "$DB" \
        --source data/submissions.jsonl \
        --assignments data/assignments.json >&2
fi

exec school-lab serve --db "$DB" --assignments data/assignments.json \
    --auth-config "$AUTH" --host 0.0.0.0 --port 8000
