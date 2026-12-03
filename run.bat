@echo off
cd /d %~dp0
echo 编译 Java 源码 ...
javac -d java/build java/src/com/examnotes/*.java
if errorlevel 1 (
    echo 编译失败，请检查 JDK 是否安装。
    pause
    exit /b 1
)
echo 启动监视服务（Ctrl+C 退出）...
java -cp java/build com.examnotes.Watcher
