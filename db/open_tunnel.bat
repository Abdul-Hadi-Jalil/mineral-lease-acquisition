@echo off
title LandCo DB tunnel - keep this window open
set PATH=%PATH%;C:\Program Files\Amazon\SessionManagerPlugin\bin;%LOCALAPPDATA%\Programs\Amazon\AWSCLIV2

echo Checking AWS login...
aws sts get-caller-identity --profile landco --region us-east-2 >nul 2>&1
if errorlevel 1 (
  echo AWS login expired. Signing in - open the link below in your browser if it does not open.
  aws login --region us-east-2 --profile landco
)

echo.
echo Opening tunnel: pgAdmin can connect to 127.0.0.1:15432
echo Keep this window open. Close it (or Ctrl+C) to stop the tunnel.
echo The tunnel closes by itself after about 20 minutes without use - just run this file again.
echo.
aws ssm start-session --target i-0123456789abcdef0 --document-name AWS-StartPortForwardingSessionToRemoteHost --parameters "host=landco-db.<your-db-id>.us-east-2.rds.amazonaws.com,portNumber=5432,localPortNumber=15432" --profile landco --region us-east-2
pause
