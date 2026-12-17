# mozuk terminal demo. Re-record with: python docs/demo/record.py
# Runs in the recorder container on synthetic data from make_dataset.py.

Output demo.gif
Output demo.mp4

Set Shell "bash"
Set FontFamily "JetBrains Mono"
Set FontSize 17
Set LineHeight 1.25
Set Width 1400
Set Height 860
Set Padding 28
Set Margin 24
Set MarginFill "#0B1013"
Set BorderRadius 12
Set WindowBar Colorful
Set Framerate 20
Set TypingSpeed 55ms
Set CursorBlink false
Set Theme { "name": "Mozuk Dark", "background": "#11171B", "foreground": "#E4EAEE", "cursor": "#5CC4B3", "selection": "#2A343B", "black": "#1A2228", "red": "#E5737A", "green": "#5CC4B3", "yellow": "#E3C07B", "blue": "#7AAFD9", "magenta": "#C49BD6", "purple": "#C49BD6", "cyan": "#7FD1C4", "white": "#C9D2D8", "brightBlack": "#5A6870", "brightRed": "#F08C92", "brightGreen": "#7FD6C7", "brightYellow": "#EDD29B", "brightBlue": "#9CC4E6", "brightMagenta": "#D6B5E3", "brightPurple": "#D6B5E3", "brightCyan": "#A3E0D6", "brightWhite": "#F4F7F9" }

Hide
Type "source /demo/setup.sh"
Enter
Wait@120s /\$\s*$/
Show

Sleep 800ms
Type "mozuk doctor"
Sleep 500ms
Enter
Wait@60s /\$\s*$/
Sleep 3.5s

Hide
Type "clear"
Enter
Sleep 300ms
Show
Type "mozuk archive"
Sleep 500ms
Enter
Wait@60s /\$\s*$/
Sleep 2.5s

Hide
Type "clear"
Enter
Sleep 300ms
Show
Type "mozuk forge status"
Sleep 500ms
Enter
Wait@60s /\$\s*$/
Sleep 6s
