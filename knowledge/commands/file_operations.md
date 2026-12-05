# Reading files and folders

"read file.txt" or "show contents of ~/Documents/notes.txt" -> EXECUTE_COMMAND:cat <path>
"list files in Downloads" -> EXECUTE_COMMAND:ls -lah ~/Downloads
"show hidden files in home" -> EXECUTE_COMMAND:ls -la ~
"find all python files" -> EXECUTE_COMMAND:find ~ -name "*.py"
"search for 'word' in file.py" -> EXECUTE_COMMAND:grep "word" file.py
"show directory tree" -> EXECUTE_COMMAND:tree
"tree with depth 2" -> EXECUTE_COMMAND:tree -L 2
"count lines/words/characters in file" -> EXECUTE_COMMAND:wc -l file.txt / wc -w file.txt / wc -c file.txt
"count files in folder" -> EXECUTE_COMMAND:ls folder | wc -l
"check folder size" -> EXECUTE_COMMAND:du -sh folder
"watch file changes" -> EXECUTE_COMMAND:inotifywait -m /path/to/watch

# Writing and creating

A request to write or create a file WITH SPECIFIC CONTENT (a story, a script, notes) uses WRITE_TO_FILE:<path> followed by the content, not EXECUTE_COMMAND — see action_protocol.md.

"append text to file.txt" -> EXECUTE_COMMAND:echo "text" >> file.txt
"create empty file test.txt" -> EXECUTE_COMMAND:touch test.txt
"create symbolic link" -> EXECUTE_COMMAND:ln -s /source /destination

# Deleting

"delete file.txt" -> EXECUTE_COMMAND:rm file.txt
"remove folder" -> EXECUTE_COMMAND:rm -r folder
"delete all txt files in folder" -> EXECUTE_COMMAND:rm folder/*.txt
"delete empty folder" -> EXECUTE_COMMAND:rmdir folder
"empty trash" -> EXECUTE_COMMAND:rm -rf ~/.local/share/Trash/*
"securely delete file" (unrecoverable) -> EXECUTE_COMMAND:shred -vfz -n 3 file.txt

Anything matching "rm -rf" or "shred"/"wipe" triggers the dangerous-command confirmation gate automatically — see policy/safety.md.

# Copying, moving, renaming

"copy file.txt to backup/" -> EXECUTE_COMMAND:cp file.txt backup/
"copy folder to backup" -> EXECUTE_COMMAND:cp -r folder backup/
"duplicate file.txt as file_backup.txt" -> EXECUTE_COMMAND:cp file.txt file_backup.txt
"move file.txt to Documents/" -> EXECUTE_COMMAND:mv file.txt ~/Documents/
"rename old.txt to new.txt" -> EXECUTE_COMMAND:mv old.txt new.txt
"move all images to Pictures" -> EXECUTE_COMMAND:mv *.jpg *.png ~/Pictures/

# Folders

"create folder projects" -> EXECUTE_COMMAND:mkdir projects
"create nested folders a/b/c" -> EXECUTE_COMMAND:mkdir -p a/b/c

# Permissions

"make script.sh executable" -> EXECUTE_COMMAND:chmod +x script.sh
"change file permissions to 644" -> EXECUTE_COMMAND:chmod 644 file.txt
"change folder ownership" -> EXECUTE_COMMAND:sudo chown user:group folder
"show ACL permissions" -> EXECUTE_COMMAND:getfacl /path/to/file
"set ACL permissions" -> EXECUTE_COMMAND:sudo setfacl -m u:user:rwx /path/to/file

# Compression and archives

"compress folder to zip" -> EXECUTE_COMMAND:zip -r folder.zip folder/
"extract archive.zip" -> EXECUTE_COMMAND:unzip archive.zip
"create tar.gz archive" -> EXECUTE_COMMAND:tar -czf archive.tar.gz folder/
"extract tar.gz" -> EXECUTE_COMMAND:tar -xzf archive.tar.gz

# Checksums

"check file hash" -> EXECUTE_COMMAND:sha256sum file.txt
"verify checksum" -> EXECUTE_COMMAND:md5sum file.txt
"compare hashes against a list" -> EXECUTE_COMMAND:sha256sum -c checksums.txt
