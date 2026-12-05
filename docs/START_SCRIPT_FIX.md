# Community startup hot patch v1.0.8

Fixes Windows PowerShell path parsing for `-ProjectDir`: batch now passes `%CD%` (without trailing slash) instead of `%~dp0`, and PowerShell normalizes input before GetFullPath.

Extract at the project root, preserving folders. Test `--start`, `--stop`, `--restart`. Do not deploy this Windows batch/PowerShell launcher to GoDaddy Linux hosting.
