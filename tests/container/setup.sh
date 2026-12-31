#!/bin/bash
# Builds a pretend ForeverCore install: user "gamer", ~/wow/server, a git checkout and a fake cmake/make.
set -e
useradd -m -s /bin/bash gamer; H=/home/gamer/wow; mkdir -p $H/server/{bin,etc,logs}
mk() { for b in worldserver bnetserver; do sed "s/@REV@/$1/" /test/fakeserver.py > "$2/$b"; chmod +x "$2/$b"; done; }
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t
git init -q -b forever /srv/upstream; cd /srv/upstream; echo 1 > core.txt; echo build > .gitignore; git add .; git commit -qm "0.1.0: first"
git clone -q /srv/upstream $H/ForeverCore; cd $H/ForeverCore; git checkout -q -b my-patch; echo p > patch.txt; git add .; git commit -qm "my local patch"; git branch -q --unset-upstream 2>/dev/null || true
mkdir -p build src; printf 'CMAKE_INSTALL_PREFIX:PATH=%s\nCMAKE_HOME_DIRECTORY:INTERNAL=%s\n' $H/server $H/ForeverCore > build/CMakeCache.txt
mk $(git rev-parse --short=12 HEAD) $H/server/bin
cd /srv/upstream; echo 2 > core.txt; mkdir sql; touch sql/2026_01_01_00_auth_classic_71999.sql; git add .; git commit -qm "0.2.0: escorts, loot and dungeon fixes"; echo 3 >> core.txt; git commit -qam "Accept client 1.60.1.71999"
cat > /usr/local/bin/cmake <<'X'
#!/bin/bash
[ "$1" = --install ] || { echo "Build files have been written"; exit 0; }
D=$DESTDIR/home/gamer/wow/server; mkdir -p $D/bin $D/etc; r=$(git -C /home/gamer/wow/ForeverCore rev-parse --short=12 HEAD)
for b in worldserver bnetserver; do sed "s/@REV@/$r/" /test/fakeserver.py > $D/bin/$b; [ -e /tmp-bad ] && sed -i 's/"@BAD@" ==/"yes" ==/' $D/bin/$b; chmod +x $D/bin/$b; done; echo new > $D/etc/worldserver.conf.dist
X
cat > /usr/local/bin/make <<'X'
#!/bin/bash
[ -e /slow ] && sleep 60
for p in 20 60 100; do echo "[ $p%] Built target part$p"; done
X
chmod +x /usr/local/bin/{cmake,make}
P="127.0.0.1;3306;trinity;s3cret pass"
cat > $H/server/etc/worldserver.conf <<X
[worldserver]
LoginDatabaseInfo     = "$P;auth"
WorldDatabaseInfo     = "$P;world"
CharacterDatabaseInfo = "$P;characters"
HotfixDatabaseInfo    = "$P;hotfixes"
LogsDir = "../logs"
Realm.AlsoAcceptBuilds = ""
Rate.XP.Kill = 1
Rate.XP.Quest = 1
MaxPlayerLevel = 60
X
printf '[bnetserver]\nRealm.AlsoAcceptBuilds = ""\n' > $H/server/etc/bnetserver.conf
echo "World initialized" > $H/server/logs/Server.log
mkdir -p $H/server/etc/worldserver.conf.d; [ -n "$BOTS" ] && touch $H/server/etc/worldserver.conf.d/playerbot.conf
chown -R gamer:gamer /home/gamer /srv/upstream
cat > /test/db.sql <<'X'
CREATE USER 'trinity'@'%' IDENTIFIED BY 's3cret pass'; GRANT ALL ON *.* TO 'trinity'@'%';
CREATE DATABASE auth; CREATE DATABASE characters; CREATE DATABASE world; CREATE DATABASE hotfixes; USE auth;
CREATE TABLE battlenet_accounts (id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY, email VARCHAR(320), joindate TIMESTAMP DEFAULT CURRENT_TIMESTAMP, last_login TIMESTAMP NULL, locked TINYINT DEFAULT 0);
CREATE TABLE account (id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY, username VARCHAR(32) NOT NULL DEFAULT '' UNIQUE, salt BINARY(32) NOT NULL, verifier BINARY(32) NOT NULL, email VARCHAR(255) NOT NULL DEFAULT '', reg_mail VARCHAR(255) NOT NULL DEFAULT '', joindate TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, last_ip VARCHAR(15) NOT NULL DEFAULT '127.0.0.1', battlenet_account INT UNSIGNED NULL);
CREATE TABLE account_access (AccountID INT UNSIGNED NOT NULL, SecurityLevel TINYINT UNSIGNED NOT NULL, RealmID INT NOT NULL DEFAULT -1, Comment VARCHAR(255), PRIMARY KEY (AccountID, RealmID));
CREATE TABLE account_banned (id INT UNSIGNED, active TINYINT); CREATE TABLE realmlist (id INT, gamebuild INT); INSERT INTO realmlist VALUES (1, 71346);
CREATE TABLE characters.characters (guid INT PRIMARY KEY, account INT, name VARCHAR(12), level INT, race INT, class INT, zone INT, map INT, online INT);
INSERT INTO battlenet_accounts (id,email,joindate,last_login) VALUES (1,'ADMIN@EXAMPLE.COM','2026-01-02',NOW()),(2,'ALEX@EXAMPLE.COM','2026-01-09',NOW()),(3,'SAM@EXAMPLE.COM','2026-02-14',NULL),(4,'PBV2_0001@PLAYERBOT-V2.LOCAL',NOW(),NULL);
INSERT INTO account (id,username,salt,verifier,battlenet_account) VALUES (1,'1#1','a','b',1),(2,'2#1','a','b',2),(3,'3#1','a','b',3),(4,'4#1','a','b',4); INSERT INTO account_access VALUES (1,3,-1,NULL);
INSERT INTO characters.characters VALUES (1,1,'Brannock',42,1,1,38,0,1),(2,2,'Elowyn',37,4,11,331,1,1),(3,2,'Tamsin',18,3,3,1,0,1),(4,4,'Rusk',35,2,1,17,1,1),(5,4,'Mirel',22,5,8,130,0,1),(6,4,'Hodric',51,3,2,51,0,1);
X
cat > /etc/systemd/system/testdb.service <<'X'
[Unit]
After=mysql.service
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/bash -c 'until mysqladmin ping --silent; do sleep 1; done; [ -e /test/db.done ] || { mysql < /test/db.sql && touch /test/db.done; }'
[Install]
WantedBy=multi-user.target
X
systemctl enable testdb.service mysql.service
