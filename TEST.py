def retrieve(query: str):
    # 1.将 query 转成小写并拆分成关键词
    lower_query = query.lower()
    query = lower_query.split()

    print(lower_query)
    print(query)


retrieve("hello WORD PYTHON")
