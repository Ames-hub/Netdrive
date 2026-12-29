from library.database import manage, tables

def get_directory(path: str):
    with manage.get_session() as session:
        # Gets all files and folders with the parent directory of path
        file_records = (
            session.query(tables.file_record)
            .filter(tables.file_record.directory == path)
            .all()
        )
    subdirectories = find_subdirs(path)

    directory = []
    for subdir in subdirectories:
        directory.append({
            "name": subdir,
            "is_dir": True,
        })

    for file in file_records:
        directory.append({
            "name": file.filename,
            "is_dir": False,
            "size": file.size_bytes,
            "mime_type": file.mime_type,
            "creation_time": file.creation_time,
            "last_modified": file.last_modified,
            "last_accessed": file.last_accessed,
        })

    return directory

def find_subdirs(path: str) -> list[str]:
    if not path.endswith("/"):
        path += "/"

    with manage.get_session() as session:
        records = (
            session.query(tables.file_record.directory)
            .filter(tables.file_record.directory.startswith(path))
            .distinct()
            .all()
        )

    subdirectories = set()

    for record in records:
        relative_path = record[0][len(path):]
        directory = relative_path.split("/", 1)[0]

        if directory:
            subdirectories.add(directory)

    return sorted(subdirectories)