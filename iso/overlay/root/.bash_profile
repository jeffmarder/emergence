# Live ISO: tty1 runs the installer, tty2 htop, tty3 the install log (Alt+F1..F3 switch
# between them). Other consoles are plain root shells.
[[ -f ~/.bashrc ]] && . ~/.bashrc

case $(tty) in
/dev/tty1)
	[[ -n ${EMERGENCE_STARTED:-} ]] && return
	export EMERGENCE_STARTED=1
	# Console palette the TUI is designed for: Gentoo purple for ANSI magenta, a real yellow
	# instead of VGA brown, and a softer black. Lines: red, green, blue values of the 16 colors.
	# It applies to every console.
	setvtrgb /etc/emergence/vtrgb 2>/dev/null
	if [[ -e /run/emergence-auto.active ]]; then
		echo "An unattended install is running. Follow it with: journalctl -fu emergence-auto"
	else
		emergence
		echo
		echo "Run 'emergence' to start the installer again."
		echo "To fix an installed system: 'emergence rescue' unlocks it, mounts it and gives you a shell in it."
		echo "No network? Wired connections are automatic; for Wi-Fi run 'nmtui'."
	fi
	;;
/dev/tty2)
	# Leaving htop logs out, and getty logs in again: htop comes back.
	exec htop
	;;
/dev/tty3)
	clear
	echo "emergence install log: /var/log/emergence/install.log"
	echo "It appears here once the install starts. Alt+F1: back to the installer."
	echo
	exec tail -n +1 -F /var/log/emergence/install.log 2>/dev/null
	;;
esac
