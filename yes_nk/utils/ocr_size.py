"""How large a picture text is read from.

0 = as captured, never shrunk first.  Text used to be read from the frame
shrunk to 720 high; on a 2560x1440 game that halves every character, and
multi-stroke ones came back wrong.  At the captured size they read right,
and no slower: the text finder shrinks to 960 wide by itself, only the word
reader sees the extra detail.
"""

READ_HEIGHT = 0
