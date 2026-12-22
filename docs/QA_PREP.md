# Questions you may be asked

**Is this real data?**
The survey is: 707 districts from NFHS-5, 2019 to 2021. The example on the first page is invented and says so.

**Version 1 showed scheme spending. What happened to it?**
Those figures were randomly generated, so we removed them, along with the features that only simulated something. Say this plainly if anyone remembers the old version.

**Why not use a language model to match districts?**
A wrong match looks just like a right one. Fixed rules give the same answer every time, and a reason you can check.

**How accurate is it?**
On a list we didn't build with, 727 of 727 matches agreed with someone else's codes, and 25 rows were left open. That isn't proof it's never wrong. A new file with unusual spellings will leave more rows open.

**614 of 629 agree on census codes. What about the other 15?**
Thirteen are in Andhra Pradesh, where the other project's numbering starts after Telangana's districts were removed. The other two are Virudhunagar and Purba Bardhaman, where the name is the same in both lists but the census code isn't.

**Why DuckDB?**
It runs inside Python with no server, handles columns quickly, and can be locked so that visitors' SQL can't reach files or the network.

**Can it handle a large file?**
The website takes up to 4 MB and shows the first 2,000 rows. The command line has no fixed limit, but the file must fit in memory.

**What would you build next?**
Block and tehsil matching, a newer directory snapshot, and a history of splits so old figures can be compared fairly.
