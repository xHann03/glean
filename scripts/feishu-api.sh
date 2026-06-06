#!/bin/bash
# 飞书 API 工具脚本
# 用法: source this file, then call functions

FEISHU_BASE="https://open.feishu.cn/open-apis"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$SCRIPT_DIR/../.env"

load_env() {
  if [ ! -f "$ENV_FILE" ]; then
    echo "ERROR: .env file not found at $ENV_FILE"
    echo "Copy .env.example to .env and fill in your credentials"
    return 1
  fi
  set -a
  source "$ENV_FILE"
  set +a
}

# 获取 tenant_access_token
get_token() {
  load_env || return 1
  local resp
  resp=$(curl -s -X POST "$FEISHU_BASE/auth/v3/tenant_access_token/internal" \
    -H "Content-Type: application/json" \
    -d "{\"app_id\":\"$FEISHU_APP_ID\",\"app_secret\":\"$FEISHU_APP_SECRET\"}")
  
  local code
  code=$(echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin).get('code','-1'))" 2>/dev/null)
  if [ "$code" != "0" ]; then
    echo "ERROR: Failed to get token. Response: $resp"
    return 1
  fi
  
  FEISHU_TOKEN=$(echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin)['tenant_access_token'])")
  echo "$FEISHU_TOKEN"
}

# 创建飞书文档并写入内容
# $1 = markdown 文件路径
# 返回: document_id
create_document() {
  local md_file="$1"
  local title
  title=$(head -1 "$md_file" | sed 's/^# //')
  
  local token
  token=$(get_token) || return 1

  # 创建空文档
  local resp
  resp=$(curl -s -X POST "$FEISHU_BASE/docx/v1/documents" \
    -H "Authorization: Bearer $token" \
    -H "Content-Type: application/json" \
    -d "{\"title\":\"$title\"}")

  local doc_id
  doc_id=$(echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin)['data']['document']['document_id'])" 2>/dev/null)
  
  if [ -z "$doc_id" ]; then
    echo "ERROR: Failed to create document. Response: $resp"
    return 1
  fi

  echo "$doc_id"
}

# 将文档添加到知识库
# $1 = document_id, $2 = title
add_to_wiki() {
  local doc_id="$1"
  local title="$2"
  
  load_env || return 1
  local token
  token=$(get_token) || return 1

  local resp
  resp=$(curl -s -X POST "$FEISHU_BASE/wiki/v2/spaces/$FEISHU_WIKI_SPACE_ID/nodes" \
    -H "Authorization: Bearer $token" \
    -H "Content-Type: application/json" \
    -d "{\"obj_type\":\"docx\",\"obj_token\":\"$doc_id\",\"title\":\"$title\"}")

  local code
  code=$(echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin).get('code','-1'))" 2>/dev/null)
  
  if [ "$code" = "0" ]; then
    local node_token
    node_token=$(echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin)['data']['node']['node_token'])" 2>/dev/null)
    echo "$node_token"
  else
    echo "ERROR: Failed to add to wiki. Response: $resp"
    return 1
  fi
}

# 向多维表格添加一条记录
# 接受 JSON 格式的 fields 参数
# $1 = JSON string of fields
add_bitable_record() {
  local fields_json="$1"
  
  load_env || return 1
  local token
  token=$(get_token) || return 1

  local resp
  resp=$(curl -s -X POST "$FEISHU_BASE/bitable/v1/apps/$FEISHU_BITABLE_APP_TOKEN/tables/$FEISHU_BITABLE_TABLE_ID/records" \
    -H "Authorization: Bearer $token" \
    -H "Content-Type: application/json" \
    -d "{\"fields\":$fields_json}")

  local code
  code=$(echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin).get('code','-1'))" 2>/dev/null)
  
  if [ "$code" = "0" ]; then
    echo "OK"
  else
    echo "ERROR: Failed to add record. Response: $resp"
    return 1
  fi
}

# 上传文件到飞书云空间
# $1 = 本地文件路径, $2 = 文件名（含扩展名）
# 返回: file_token
upload_to_drive() {
  local file_path="$1"
  local file_name="$2"

  if [ ! -f "$file_path" ]; then
    echo "ERROR: File not found: $file_path"
    return 1
  fi

  load_env || return 1
  local token
  token=$(get_token) || return 1

  local file_size
  file_size=$(wc -c < "$file_path" | tr -d ' ')

  local resp
  resp=$(curl -s -X POST "$FEISHU_BASE/drive/v1/files/upload_all" \
    -H "Authorization: Bearer $token" \
    -F "file_name=$file_name" \
    -F "parent_type=explorer" \
    -F "parent_node=${FEISHU_DRIVE_FOLDER:-}" \
    -F "size=$file_size" \
    -F "file=@$file_path")

  local code
  code=$(echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin).get('code','-1'))" 2>/dev/null)

  if [ "$code" = "0" ]; then
    local file_token
    file_token=$(echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin)['data']['file_token'])" 2>/dev/null)
    echo "$file_token"
  else
    echo "ERROR: Failed to upload file. Response: $resp"
    return 1
  fi
}

# 验证配置是否正确
verify_setup() {
  echo "=== 验证飞书配置 ==="
  
  echo -n "1. 获取 Token... "
  local token
  token=$(get_token)
  if [ $? -eq 0 ]; then
    echo "OK"
  else
    echo "FAILED"
    return 1
  fi

  echo -n "2. 检查知识库权限... "
  load_env
  local resp
  resp=$(curl -s "$FEISHU_BASE/wiki/v2/spaces/$FEISHU_WIKI_SPACE_ID/nodes?parent_node_token=$FEISHU_PODCAST_PARENT&page_size=1" \
    -H "Authorization: Bearer $token")
  local code
  code=$(echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin).get('code','-1'))" 2>/dev/null)
  if [ "$code" = "0" ]; then
    echo "OK"
  else
    echo "FAILED - check wiki permissions and node tokens"
  fi

  echo -n "3. 检查多维表格权限... "
  resp=$(curl -s "$FEISHU_BASE/bitable/v1/apps/$FEISHU_BITABLE_WIKI_TOKEN/tables/$FEISHU_BITABLE_TABLE_ID/records?page_size=1" \
    -H "Authorization: Bearer $token")
  code=$(echo "$resp" | python3 -c "import sys,json; print(json.load(sys.stdin).get('code','-1'))" 2>/dev/null)
  if [ "$code" = "0" ]; then
    echo "OK"
  else
    echo "FAILED - check BITABLE_WIKI_TOKEN, TABLE_ID and bitable permissions"
  fi

  echo "=== 验证完成 ==="
}

# 如果直接运行此脚本（非 source），执行验证
if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  verify_setup
fi
