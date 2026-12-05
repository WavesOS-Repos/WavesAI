# Compiling

"compile a C program" -> EXECUTE_COMMAND:gcc program.c -o program
"compile a C++ program" -> EXECUTE_COMMAND:g++ program.cpp -o program
"compile with optimization" -> EXECUTE_COMMAND:gcc -O2 program.c -o program

# Make and build systems

"run makefile" -> EXECUTE_COMMAND:make
"clean build" -> EXECUTE_COMMAND:make clean
"install after build" -> EXECUTE_COMMAND:sudo make install
"build with parallel jobs" -> EXECUTE_COMMAND:make -j$(nproc)
"configure cmake" -> EXECUTE_COMMAND:cmake -B build -S .
"build with cmake" -> EXECUTE_COMMAND:cmake --build build
"install cmake build" -> EXECUTE_COMMAND:sudo cmake --install build
"configure autotools" -> EXECUTE_COMMAND:./configure --prefix=/usr

# Arch packaging

"build an Arch package" -> EXECUTE_COMMAND:makepkg -si
"build without installing" -> EXECUTE_COMMAND:makepkg
"clean package build" -> EXECUTE_COMMAND:makepkg -c
"install a built package" -> EXECUTE_COMMAND:sudo pacman -U package.pkg.tar.zst

# Git

"clone a repo" -> EXECUTE_COMMAND:git clone <url>
"pull latest changes" -> EXECUTE_COMMAND:git pull
"push to remote" -> EXECUTE_COMMAND:git push origin main
"git status" -> EXECUTE_COMMAND:git status
"git commit" -> EXECUTE_COMMAND:git commit -m "<message>"

# Environment

"set an environment variable" -> EXECUTE_COMMAND:export VAR=value
"show environment" -> EXECUTE_COMMAND:printenv
"add to PATH" -> EXECUTE_COMMAND:export PATH=$PATH:/new/path
