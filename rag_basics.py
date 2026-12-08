from sqlalchemy.orm import Session
from sqlalchemy import select, delete

from ai_task_manager.database import engine
from ai_task_manager.models import DocumentChunk


from openai import OpenAI
from dotenv import load_dotenv
load_dotenv()

from math import sqrt

client = OpenAI(timeout=20.0, max_retries=2)

documents = [
    {
        "id": "backup-policy",
        "text": "Database backup runs every Friday at 4 PM."
    },
    {
        "id": "deployment-guide",
        "text": "Before deployment, run Alembic database migrations."
    },
    {
        "id": "security-guide",
        "text": "JWT tokens authenticate API requests."
    }
]

def retrieve(query: str, documents: list[dict]):

    # 1.将 query 转成小写并拆分成关键词
    lower_query = query.lower()
    keywords = lower_query.split()
    # 2.遍历docs
    # 计算query里的某个字符在每个doc里面的score
    # 需要有个result来存储每个doc的分数
    result = []
    for doc in documents:
        text = doc["text"].lower()

        for keyword in keywords:
            if keyword in text:
                score += 1
        if score > 0:
            result.append({
                "id": doc["id"],
                "text": doc["text"],
                "score": score,
            })

    # 已经遍历完所有doc，根据doc的score进行从高到低排序
    result.sort(key=lambda item: item["score"], reverse=True)
    return result[:2]



# results = retrieve("Database BACKUP", documents)
# print(results)




# answer = answer_with_rag(
#     "When does the database backup run?",
#     documents,
# )

# print(answer)

# answer = answer_with_rag(
#     "What is the company's annual revenue?",
#     documents,
# )

# print(answer)



def get_embedding(text: str) -> list[float]:
    response = client.embeddings.create(
        model="text-embedding-3-small",
        input=text
    )

    vector = response.data[0].embedding

    return vector

# a = "How do I back up my database?"
# b = "What is the procedure for saving a copy of our data?"
# c = "How do JWT access tokens work?"

# vector_a = get_embedding(a)
# vector_b = get_embedding(b)
# vector_c = get_embedding(c)

# print(type(vector_a))
# print(len(vector_a))
# print(vector_a[:5])


def cosine_similarity(a: list[float],
    b: list[float]
    ) -> float:
    # 1.计算a和b的点积
    dot_product = sum(x * y for x, y in zip(a, b))
    # 2.计算向量a的模长
    norm_a = sqrt(sum(x * x for x in a))
    #3.计算向量b的模长
    norm_b = sqrt(sum(x * x for x in b))
    # 4.计算余弦相似度并返回
    cosine_score = dot_product/(norm_a * norm_b)
    return cosine_score


# similarity_ab = cosine_similarity(vector_a, vector_b)
# similarity_ac = cosine_similarity(vector_a, vector_c)

# print("A vs B:", similarity_ab)
# print("A vs C:", similarity_ac)

indexed_docs = []
# 1.把文档转换成向量
for doc in documents:
    vector = get_embedding(doc["text"])
# 2.把得到的向量加入到原doc中，让doc具有embedding这一key

    indexed_docs.append(
        {
            "id":doc["id"],
            "text":doc["text"],
            "embedding":vector
        }
    )

# 语义检索：计算cosine score并得到与question相似度前2的doc的信息
def semantic_retrieve(
        question: str,
        indexed_docs: list[dict],
        top_k: int = 2,
        min_score: float = 0.30,
):
    # 1.得到question的vector
    qs_vector = get_embedding(question)
    # 2.计算它与每个doc的text的vector的cosine score
    results = []
    for doc in indexed_docs:
        score = cosine_similarity(qs_vector, doc["embedding"])  #得到一个数字
        if score >= min_score:
            results.append(
                {
                    "id":doc["id"],
                    "source_id": doc.get("source_id", doc["id"]),       # 优先读取 "source_id"；如果不存在，就使用 doc["id"] 作为默认值
                    "text":doc["text"],
                    "score":score
                }
            )

    # 3.按 score 从高到低排序
    results.sort(key=lambda item: item["score"], reverse=True)
    # 4.返回前top_k个结果
    return results[:top_k]


# results = semantic_retrieve(
#     "When are our data snapshots scheduled?",
#     indexed_docs,
# )

# print(results)





# answer = answer_with_rag(
#     "When are our data snapshots scheduled?",
#     indexed_docs,
# )

# print(answer)


# results = semantic_retrieve(
#     "What is our company's annual revenue?",
#     indexed_docs,
# )

# for doc in results:
#     print(doc["id"], doc["score"])


# print("开始测试语义检索")

# print("索引文档数量:", len(indexed_docs))

# # 测试 1：知识库有相关内容
# backup_results = semantic_retrieve(
#     "When are our data snapshots scheduled?",
#     indexed_docs,
#     min_score=0.30,
# )

# print("备份问题:", backup_results)

# # 测试 2：知识库没有相关内容
# revenue_results = semantic_retrieve(
#     "What is our company's annual revenue?",
#     indexed_docs,
#     min_score=0.30,
# )

# print("收入问题:", revenue_results)

# print("测试结束")

def chunk_document(document: dict) -> list[dict]:
    # 1.把整段text按照空行分割成一个个段落
    paragraphs = document["text"].split("\n\n")
    # 2.创建一个空列表 chunks，用于存储每个chunk的id, source_id以及text
    # enumerate()：遍历列表时，同时取得元素的位置编号和元素本身
    chunks = []
    for index, paragraph in enumerate(paragraphs, start=1):

        chunk_id = f"{document["id"]}: {index}"

        cleaned_paragraph = paragraph.strip()
        if not cleaned_paragraph:
            continue

        chunks.append(
            {
                "id":chunk_id,
                "source_id":document["id"],
                "text":cleaned_paragraph
            }
        )

    # 3.返回chunks
    return chunks




# test = chunk_document(document)

# print(test)


def chunk_text(
        text:str,
        chunk_size:int,
        chunk_overlap:int,
) -> list[str]:

    # 1. 参数验证
    if chunk_size <= 0 or not (0 <= chunk_overlap < chunk_size):
        raise ValueError("Invalid chunk_size or chunk_overlap")

    # 2.只要 Chunk 的起点还在文本范围内，就可以继续切片。
    chunks = []
    start = 0

    while start < len(text):
        end = start + chunk_size
        chunk = text[start: end]
        chunks.append(chunk)

        # 3. 如果已经处理到文本末尾，就停止
        if end >= len(text):
            break
        # 4.下一个chunk的起点和终点
        start += (chunk_size - chunk_overlap)



    return chunks


# result = chunk_text(
#     text = "ABCDEFGHIJKLMN",
#     chunk_size=6,
#     chunk_overlap=2,
# )

# print(result)


# print(chunk_text("ABCDEFGHIJKL", 6, 2))
# print(chunk_text("ABC", 6, 2))
# print(chunk_text("ABCDEFGHIJ", 6, 6))



# document = {
#     "id": "company-guide",
#     "text": (
#         "Database backups run every Friday at 4 PM. Before deployment, run Alembic migrations. JWT tokens authenticate API requests."
#     )
# }

# 把一个 chunk 转成 document
def chunk_to_document(
        document:dict,
        chunk_size:int,
        chunk_overlap:int,
) -> list[dict]:

    text = document["text"]
    chunked_texts = chunk_text(text, chunk_size=chunk_size, chunk_overlap=chunk_overlap)

    chunked_documents = []

    for index, piece in enumerate(chunked_texts, start=1):

        chunk_id = f"{document['id']}:{index}"
        chunked_documents.append(
            {
                "id": chunk_id,
                "source_id": document["id"],
                "text": piece,
            }
        )

    return chunked_documents


document = {
    "id": "company-guide",
    "text": (
        "Database backups run every Friday at 4 PM. "
        "Backup files are retained for 30 days.\n\n"
        "Before deployment, run Alembic database migrations. "
        "Check the service health after deployment.\n\n"
        "JWT tokens authenticate API requests. "
        "Expired tokens cannot access protected endpoints."
    )
}

chunks = chunk_to_document(
    document,
    chunk_size=100,
    chunk_overlap=20,
)



indexed_chunks = []

for chunk in chunks:
    vector = get_embedding(chunk["text"])
    indexed_chunks.append(
        {
        "id": chunk["id"],
        "source_id": chunk["source_id"],
        "text": chunk["text"],
        "embedding": vector,
        }
    )


# print("Chunk 数量:", len(chunks))
# print("索引数量:", len(indexed_chunks))
# print("第一个向量维度:", len(indexed_chunks[0]["embedding"]))


# results = semantic_retrieve(
#     "When are database backups scheduled?",
#     indexed_docs = indexed_chunks,
#     top_k=2,
#     min_score=0.30,
# )

# for result in results:
#     print(result)

# answer1 = answer_with_rag(
#     "When are database backups scheduled?",
#     indexed_chunks,
# )

# print("问题1:", answer1)

# answer2 = answer_with_rag(
#     "How long are backup files retained?",
#     indexed_chunks,
# )

# print("问题2:", answer2)


def smart_chunk_document(
    document: dict,
    chunk_size: int,
    chunk_overlap: int,
) -> list[dict]:
    # 1.先把text里的长内容按\n\n分割成paragraphs
    text = document["text"]
    paragraphs = text.split("\n\n")
    # 2.对paragraphs里的paragraph，比较其与chunk_size的长度，决定是否要进一步分割
    pieces = []
    for paragraph in paragraphs:
        if len(paragraph) <= chunk_size:
            pieces.append(paragraph)
        else:
            sub_chunks = chunk_text(paragraph, chunk_size=chunk_size, chunk_overlap=chunk_overlap)
            pieces.extend(sub_chunks)

    # 3.建立包含id，source_id和text的字典
    chunked_documents = []

    for index, piece in enumerate(pieces, start=1):
        chunk_id = f"{document['id']}:{index}"

        chunked_documents.append({
            "id": chunk_id,
            "source_id": document["id"],
            "text": piece,
        })

    return chunked_documents

# result = smart_chunk_document(
#     document,
#     chunk_size=60,
#     chunk_overlap=20,
# )

# for chunk in result:
#     print(chunk["id"], repr(chunk["text"]))





# 处理documents，并把切割后的chunks存入到数据库里
# 1. 使用 Smart Chunking 重新切分原文
# chunks = smart_chunk_document(
#     document,
#     chunk_size=160,
#     chunk_overlap=20,
# )

# records = []

# for chunk in chunks:
#     # 1.把文本转换成向量
#     vector = get_embedding(chunk["text"])
#     # 2.创建DocumentChunk对象
#     chunk_doc = DocumentChunk(
#         id = chunk["id"],
#         source_id = chunk["source_id"],
#         text = chunk["text"],
#         embedding = vector
#     )

#     records.append(chunk_doc)

# # 3. 一个事务中删除旧索引并写入新索引
# with Session(engine) as session:
#     with session.begin():
#         session.execute(
#             delete(DocumentChunk).where(
#                 DocumentChunk.source_id == document["id"]
#             )
#         )

#         session.add_all(records)


# print(f"重新索引完成:{len(records)}个chunks")

# with Session(engine) as session:
#     saved_chunks = session.scalars(
#         select(DocumentChunk)
#         .where(DocumentChunk.source_id == document["id"])
#         .order_by(DocumentChunk.id)
#     ).all()

#     for saved in saved_chunks:
#         print(saved.id, repr(saved.text), len(saved.embedding))





def db_semantic_retrieve(question:str, top_k:int = 2):
    # 1. 那用户的question变成vector
    query_vector = get_embedding(question)
    # 2. 构造余弦距离表达式
    # 从类名开始写，是因为这里不是在取“某一条 DocumentChunk 记录的 embedding 值”，
    # 而是在构造一条 SQL 查询表达式
    # DocumentChunk.embedding: 数据库表的 embedding 这一列
    # .cosine_distance(query_vector):计算数据库中这一列的每个 embedding，和 query_vector 之间的余弦距离
    distance = DocumentChunk.embedding.cosine_distance(
        query_vector
    ).label("distance")  # 给这个计算结果取名字,是SQL 查询结果里的列名
    # 3.构造 SQL
    # 每一行查询结果包含两个部分：一个 DocumentChunk ORM 对象，以及数据库计算出的距离。
    stmt = (select(DocumentChunk, distance)
    .order_by(distance)
    .limit(top_k)
    )
    # 4.数据库执行
    with Session(engine) as session:
        rows = session.execute(stmt).all()  # 同时取距离，所以改用 execute()
    # 5.转换为字典式检索结果格式
    results = []
    for doc, dist in rows:
        results.append({
            "id": doc.id,
            "source_id": doc.source_id,
            "text": doc.text,
            "distance": float(dist),
            "score": 1 - float(dist),
        })

    return results


# questions = [
#     "When are database backups scheduled?",
#     "How do we authenticate API requests?",
# ]

# for question in questions:
#     print("\nQuestion:", question)

#     results = db_semantic_retrieve(question, top_k=2)

#     for result in results:
#         print(
#             result["id"],
#             "score:",
#             round(result["score"], 4),
#         )


def answer_with_rag(question: str):
    # 1.得到语义检索结果：包含多个字典的列表
    retrieve_docs = db_semantic_retrieve(question, top_k=2)
    # 2.如果检索结果是空的

    # 3.有文档，把这些字典变成一段可以交给 LLM 阅读的字符串
    # {'id': 'backup-policy', 'text': 'Database backup runs every Friday at 4 PM.', 'score': 2}
    filtered_docs = []
    for doc in retrieve_docs:
        if doc["score"] >= 0.30:
            filtered_docs.append(doc)

    if not retrieve_docs:
        return ("Can't get answers from documents")

    retrieve_docs = filtered_docs

    # "".join()：用前面的“分隔符”，把后面列表里的多个字符串连接成一个大字符串。
    texts = []

    for doc in retrieve_docs:
        texts.append(
            f"[Chunk: {doc['id']}; Source: {doc['source_id']}]\n"
            f"{doc['text']}"
        )

    context = "\n\n".join(texts)

    # 4.调用 client.responses.create()
    # 准备发给llm的inout，把context和question放一起
    llm_input = (f"Reference documents:\n{context}\n\n"
            f"Question:\n{question}"
    )

    response = client.responses.create(
        model="gpt-5.6-luna",
        instructions=(
            "Answer using only the provided context. "
            "If the context does not support an answer, say you don't know. "
            "Cite the exact Chunk ID and Source ID supporting your answer."
        ),
        input=llm_input,
    )
    # 5. 返回lmm回复结果
    return response.output_text



print(answer_with_rag(
    "How do we authenticate API requests?"
))

print(answer_with_rag(
    "What is the company's annual revenue?"
))
