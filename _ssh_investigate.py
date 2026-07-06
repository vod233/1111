# -*- coding: utf-8 -*-
"""
云端授权码机制只读调查脚本
仅执行只读命令，不修改任何服务器文件。
"""
import paramiko
import sys

HOST = '106.52.54.51'
USER = 'root'
PWD = 'dt!/L9*5?YXTA'
ROOT = '/www/wwwroot/CloudSever.lcjx.yun'

def run(c, cmd, label=None):
    if label:
        print('\n' + '=' * 80)
        print('### ' + label)
        print('>>> ' + cmd)
        print('=' * 80)
    i, o, e = c.exec_command(cmd, timeout=60)
    out = o.read().decode('utf-8', errors='replace')
    err = e.read().decode('utf-8', errors='replace')
    if out:
        print(out)
    if err.strip():
        print('--- STDERR ---')
        print(err)

def main():
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    print('Connecting to %s ...' % HOST)
    c.connect(HOST, username=USER, password=PWD, timeout=15)
    print('Connected.\n')

    # 1. 目录结构
    run(c, 'ls -la %s' % ROOT, '1a. ls -la 根目录')
    run(c, 'find %s -maxdepth 3 -type f 2>/dev/null | head -200' % ROOT, '1b. find 文件列表 (maxdepth 3)')

    # 2. 授权码相关代码文件
    run(c, 'grep -r "license" --include="*.py" -l %s 2>/dev/null' % ROOT, '2. 包含 license 的 py 文件')

    # 3. 授权码生成逻辑
    run(c, 'grep -rn "license_key\|generate_license\|create_license\|授权码\|生成授权\|发放" %s --include="*.py" 2>/dev/null' % ROOT, '3. 授权码生成逻辑')

    # 4. 授权码验证逻辑
    run(c, 'grep -rn "verify\|validate\|check_license\|校验\|验证授权" %s --include="*.py" 2>/dev/null | head -200' % ROOT, '4. 授权码验证逻辑')

    # 5. 数据库表结构 / ORM 模型
    run(c, 'grep -rn "class.*License\|Table.*license\|CREATE TABLE" %s --include="*.py" 2>/dev/null' % ROOT, '5a. ORM License 类')
    run(c, 'find %s -name "*.sql" -type f 2>/dev/null' % ROOT, '5b. 查找 .sql 文件')
    run(c, 'grep -rn "CREATE TABLE" %s 2>/dev/null | head -100' % ROOT, '5c. CREATE TABLE 语句')

    # 6. API 路由
    run(c, 'grep -rn "@app\|@router\|add_url_rule\|APIRouter\|add_route" %s --include="*.py" 2>/dev/null | grep -i "license\|auth\|code\|key" | head -200' % ROOT, '6. 授权码相关 API 路由')

    # 7. 授权码字段格式
    run(c, 'grep -rn "saa_\|license_key\|prefix\|格式\|credits\|tokens\|quota" %s --include="*.py" 2>/dev/null | head -200' % ROOT, '7. 授权码字段格式')

    # 8. 数据库配置
    run(c, 'find %s -maxdepth 2 -name "*.env*" -o -name "config*.py" -o -name "config*.json" -o -name "settings*.py" 2>/dev/null' % ROOT, '8a. 查找配置文件')
    run(c, 'grep -rn "DATABASE_URL\|SQLALCHEMY\|mysql\|MYSQL\|DB_HOST\|db_host\|sqlite" %s --include="*.py" 2>/dev/null | head -100' % ROOT, '8b. 数据库连接配置')
    run(c, 'cat %s/.env 2>/dev/null; cat %s/config.py 2>/dev/null; cat %s/config.json 2>/dev/null' % (ROOT, ROOT, ROOT), '8c. 配置文件内容')

    # 9. ops-portal / workbench
    run(c, 'grep -rn "ops-portal\|ops_portal\|workbench\|运营\|后台\|admin" %s 2>/dev/null | head -100' % ROOT, '9. ops-portal 相关')

    # 10. nginx 配置
    run(c, 'ls -la /www/server/panel/vhost/nginx/ 2>/dev/null', '10a. nginx vhost 目录')
    run(c, 'grep -rln "lcjx" /www/server/panel/vhost/nginx/ 2>/dev/null', '10b. 包含 lcjx 的 nginx 配置文件')
    run(c, 'for f in $(grep -rln "lcjx" /www/server/panel/vhost/nginx/ 2>/dev/null); do echo "=== $f ==="; cat "$f"; done', '10c. nginx 配置文件内容')

    # 额外: 项目入口与依赖
    run(c, 'ls -la %s/*.py %s/*.txt %s/*.toml %s/*.cfg 2>/dev/null' % (ROOT, ROOT, ROOT, ROOT), '11a. 项目入口与依赖文件')
    run(c, 'cat %s/requirements.txt 2>/dev/null; cat %s/pyproject.toml 2>/dev/null' % (ROOT, ROOT), '11b. 依赖列表')
    run(c, 'cat %s/app.py 2>/dev/null; cat %s/main.py 2>/dev/null; cat %s/manage.py 2>/dev/null' % (ROOT, ROOT, ROOT), '11c. 入口文件')

    # 查找所有 py 文件列表（用于后续深入）
    run(c, 'find %s -name "*.py" -type f 2>/dev/null | head -300' % ROOT, '12. 所有 py 文件列表')

    c.close()
    print('\n=== 调查完成 ===')

if __name__ == '__main__':
    main()
