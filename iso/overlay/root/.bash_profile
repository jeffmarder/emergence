# Live ISO: start the installer on tty1.
[[ -f ~/.bashrc ]] && . ~/.bashrc

if [[ $(tty) == /dev/tty1 && -z ${EMERGENCE_STARTED:-} ]]; then
	export EMERGENCE_STARTED=1
	if [[ -e /run/emergence-auto.active ]]; then
		echo "An unattended install is running. Follow it with: journalctl -fu emergence-auto"
	else
		emergence
		echo
		echo "Run 'emergence' to start the installer again."
		echo "No network? Wired connections are automatic; for Wi-Fi run 'nmtui'."
	fi
fi
